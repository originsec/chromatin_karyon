#!/usr/bin/env python3
"""Comprehensive regression, soundness, tampering, and round-trip tests for Karyon."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import karyon as k


def test_alpha_equivalence_and_scope_collision_regression():
    """
    Verify:
    1. Whitespace & local variable renames yield identical 256-bit SHA-256 content hashes.
    2. Scoped bindings inside `if`/`while` do NOT leak outward (fixes Opus/Astra collision bug!).
    """
    src_a = """
    (mod m
      (fn add_sq ((x i64) (y i64)) i64 ()
        (pre (>= x 0))
        (let a (* x x))
        (let b (* y y))
        (+ a b)))
    """
    src_b = """
    ; Renamed variables + different whitespace
    (mod m
      (fn add_sq ((alpha i64) (beta i64)) i64 ()
        (pre (>= alpha 0))
        (let u (* alpha alpha))
        (let v (* beta beta))
        (+ u v)))
    """
    # Exact collision pair flagged by Claude Opus 5.6!
    col_1 = "(mod m (fn f ((x i64) (y i64)) i64 () (if (> x 0) (let x 5)) x))"
    col_2 = "(mod m (fn f ((x i64) (y i64)) i64 () (if (> x 0) (let y 5)) y))"
    col_1_renamed = "(mod m (fn f ((x i64) (y i64)) i64 () (if (> x 0) (let t 5)) x))"

    ma = k.parse_module(src_a); k.check_module(ma); k.compute_content_hashes(ma)
    mb = k.parse_module(src_b); k.check_module(mb); k.compute_content_hashes(mb)
    m1 = k.parse_module(col_1); k.check_module(m1); k.compute_content_hashes(m1)
    m2 = k.parse_module(col_2); k.check_module(m2); k.compute_content_hashes(m2)
    m1r = k.parse_module(col_1_renamed); k.check_module(m1r); k.compute_content_hashes(m1r)

    assert len(ma.fn_map["add_sq"].content_hash) == 64
    assert ma.fn_map["add_sq"].content_hash == mb.fn_map["add_sq"].content_hash
    assert m1.fn_map["f"].content_hash != m2.fn_map["f"].content_hash, "Scope leak collision!"
    assert m1.fn_map["f"].content_hash == m1r.fn_map["f"].content_hash, "Alpha-renaming inner let changed hash!"
    print("[PASS] 256-bit alpha-equivalent hashing + if/while scope-isolation regression")


def test_mutual_recursion_scc_hashing():
    """Changing either partner in a mutually recursive cycle changes BOTH hashes."""
    src_1 = """
    (mod rec
      (fn is_even ((n i64)) bool ()
        (if (== n 0) true (is_odd (- n 1))))
      (fn is_odd ((n i64)) bool ()
        (if (== n 0) false (is_even (- n 1)))))
    """
    src_2 = """
    (mod rec
      (fn is_even ((n i64)) bool ()
        (if (== n 0) true (is_odd (- n 1))))
      (fn is_odd ((n i64)) bool ()
        (if (== n 0) true (is_even (- n 1)))))
    """
    m1 = k.parse_module(src_1); k.check_module(m1); k.compute_content_hashes(m1)
    m2 = k.parse_module(src_2); k.check_module(m2); k.compute_content_hashes(m2)
    assert m1.fn_map["is_even"].content_hash != m2.fn_map["is_even"].content_hash
    assert m1.fn_map["is_odd"].content_hash != m2.fn_map["is_odd"].content_hash
    print("[PASS] Tarjan SCC cycle hashing propagates changes across mutually recursive partners")


def test_write_effect_and_contract_purity():
    """`put` requires `write` effect, and pure contracts cannot transitively call `write` helpers."""
    bad_pure_put = """
    (mod m
      (fn sneaky ((b buf_u8)) void ()
        (put b 0 (i2u8 1))))
    """
    bad_contract_write = """
    (mod m
      (fn mutator ((b buf_u8)) bool (write)
        (put b 0 (i2u8 1))
        true)
      (fn caller ((b buf_u8)) i64 (write)
        (pre (mutator b))
        0))
    """
    for src, exp in ((bad_pure_put, "E_EFFECT"), (bad_contract_write, "E_CONTRACT_EFFECT")):
        try:
            m = k.parse_module(src)
            k.check_module(m)
            raise AssertionError(f"Expected {exp}")
        except k.KaryonError as exc:
            assert any(d.code == exp for d in exc.diagnostics), exc.diagnostics
    print("[PASS] `write` effect isolates buffer mutation & prevents impure contract calls")


def test_float_scientific_roundtrip_and_nan_inequality():
    """Small floats (1e-05) round-trip cleanly through ELF embedding, and NaN != NaN is true."""
    src = """
    (mod flt
      (fn eps_check () i64 ()
        (let eps 0.00001)
        (let nan (/ 0.0 0.0))
        (let a (if (> eps 0.0) 1 0))
        (let b (if (!= nan nan) 10 0))
        (+ a b))
      (fn main () i64 (io)
        (print_i64 (eps_check))
        0))
    """
    with tempfile.TemporaryDirectory() as td:
        bp = Path(td) / "flt_bin"
        k.build_binary(src, bp, tier="release")
        ver = k.verify_binary(bp)
        assert ver["ok"] and ver["ast_merkle_verified"] is True
        out = subprocess.run([str(bp)], capture_output=True, text=True, check=True).stdout.strip()
        assert out == "11", f"Expected 11 (eps>0 and NaN!=NaN), got {out}"
    print("[PASS] Scientific-notation float round-trip (1e-05) + IEEE-754 NaN `!=` semantics")


def test_negative_step_for_loop_and_exhaustive_if_ret():
    """Negative loop steps count down cleanly; functions ending in exhaustive `if` returns typecheck."""
    src = """
    (mod looptest
      (fn sign_ret ((x i64)) i64 ()
        (if (< x 0) (ret -1) (ret 1)))
      (fn sum_down () i64 ()
        (mut s 0)
        (for (i 5 0 -1)
          (set s (+ s i)))
        (+ s (sign_ret -3)))
      (fn main () i64 (io)
        (print_i64 (sum_down))
        0))
    """
    with tempfile.TemporaryDirectory() as td:
        bp = Path(td) / "loop_bin"
        k.build_binary(src, bp, tier="fast")
        out = subprocess.run([str(bp)], capture_output=True, text=True, check=True).stdout.strip()
        assert out == "14", f"Expected 5+4+3+2+1 + (-1) = 14, got {out}"
    print("[PASS] Negative step `for` loop + exhaustive `if` return flow")


def test_tier0_contract_trap_and_tier1_no_ub_elision():
    """Tier 0 traps on violated pre; Tier 1 cleanly elides contracts without UB llvm.assume."""
    src = """
    (mod ctest
      (fn positive_double ((x i64)) i64 ()
        (pre (> x 0))
        (post (== res (* x 2)))
        (* x 2))
      (fn main () i64 (io)
        (print_i64 (positive_double -5))
        0))
    """
    with tempfile.TemporaryDirectory() as td:
        b_fast = Path(td) / "fast"
        b_rel = Path(td) / "rel"
        k.build_binary(src, b_fast, tier="fast")
        k.build_binary(src, b_rel, tier="release")
        p_fast = subprocess.run([str(b_fast)], capture_output=True, text=True)
        assert p_fast.returncode == 101
        assert json.loads(p_fast.stdout.strip())["fn"] == "positive_double"
        # In Tier 1, contract is elided cleanly (not turned into UB assume!), so -5 * 2 = -10 deterministically
        p_rel = subprocess.run([str(b_rel)], capture_output=True, text=True, check=True)
        assert p_rel.stdout.strip() == "-10"
    print("[PASS] Tier-0 contract trap (exit 101) + Tier-1 deterministic contract elision (no UB assume)")


def test_tamper_detection_text_and_index():
    """Tampering with .text OR forging .karyon.idx MUST fail `verify` and return nonzero exit code."""
    src = """
    (mod tmod
      (fn scale ((x i64)) i64 ()
        (pre (>= x 0))
        (* x 2))
      (fn main () i64 (io)
        (print_i64 (scale 21))
        0))
    """
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        bp = td_p / "orig"
        k.build_binary(src, bp, tier="release")
        assert k.verify_binary(bp)["ok"] is True

        # 1. Tamper 1 byte inside .text!
        secs = k.read_elf64_sections(bp)
        text_sec = secs[".text"]
        raw = bytearray(bp.read_bytes())
        raw[text_sec.sh_offset] ^= 0xFF
        tampered_text = td_p / "tampered_text"
        tampered_text.write_bytes(bytes(raw))
        ver_t = k.verify_binary(tampered_text)
        assert ver_t["ok"] is False and ver_t["alloc_sections_digest_ok"] is False

        # 2. Forge a contract in .karyon.idx without touching .karyon.ast or .text!
        idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
        idx["functions"][0]["pre"] = ["(> x 999)"]
        forged_idx = td_p / "forged.idx"
        forged_idx.write_bytes(json.dumps(idx, separators=(",", ":")).encode("utf-8"))
        tampered_idx = td_p / "tampered_idx"
        subprocess.run(
            ["objcopy", "--update-section", f".karyon.idx={forged_idx}", str(bp), str(tampered_idx)],
            check=True, capture_output=True,
        )
        ver_i = k.verify_binary(tampered_idx)
        assert ver_i["ok"] is False and ver_i["idx_matches_ast"] is False
        # Confirm CLI exits nonzero on failed verify
        cli_rc = k.main(["verify", str(tampered_idx)])
        assert cli_rc == 1
    print("[PASS] Tampering with .text or forging .karyon.idx caught loudly by `verify` (exit 1)")


def test_lazy_chromatin_unfold_patch_and_stripped_mode():
    """Verify lazy single-function unfold, binary-to-binary patch, and honest stripped-mode verify."""
    src_v1 = """
    (mod calc
      (fn helper ((a i64)) i64 () (+ a 1))
      (fn scale ((x i64)) i64 ()
        (pre (>= x 0))
        (* x 2))
      (fn main () i64 (io)
        (print_i64 (scale 21))
        0))
    """
    patch_fn = "(fn scale ((x i64)) i64 () (pre (>= x 0)) (* x 3))"
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        b1 = td_p / "v1"
        b2 = td_p / "v2"
        b_strip = td_p / "stripped"

        info1 = k.build_binary(src_v1, b1, tier="release")
        unfolded = k.unfold_single_fn(b1, info1["functions"]["scale"][:12])
        assert unfolded["zstd_bytes_read"] < unfolded["total_ast_section_bytes"], "Unfold must read only one function slice!"

        info2 = k.patch_binary(b1, info1["functions"]["scale"][:12], patch_fn, b2)
        out2 = subprocess.run([str(b2)], capture_output=True, text=True, check=True).stdout.strip()
        assert out2 == "63" and info2["merkle_root"] != info1["merkle_root"]

        k.build_binary(src_v1, b_strip, tier="release", embed_ast=False, snapshot_uri="cas://sha256/demo")
        ver_s = k.verify_binary(b_strip)
        assert ver_s["ok"] is True
        assert ver_s["sections_present"] == [".karyon.prov"]
        assert ver_s["ast_merkle_verified"] == "skipped_stripped"
    print("[PASS] Lazy per-function zstd unfold + offline binary patch (42 -> 63) + honest stripped verify")


def test_round2_edge_cases_for_binder_float_ret_overflow_cli():
    """Verify Round 2 edge cases: for-binder matching fn name, while scope collision, non-finite float,
    early ret in subexpressions, INT64_MIN overflow-safe for step, and JSON CLI error."""
    # 1. for-loop binder matching function name (with reverse dependency i -> g) must NOT form false SCC!
    m_for_a = k.parse_module("(mod m (fn i () i64 () (g)) (fn g () i64 () (mut s 0) (for (i 0 3) (set s (+ s i))) s))")
    m_for_b = k.parse_module("(mod m (fn i () i64 () (g)) (fn g () i64 () (mut s 0) (for (k 0 3) (set s (+ s k))) s))")
    k.check_module(m_for_a); k.compute_content_hashes(m_for_a)
    k.check_module(m_for_b); k.compute_content_hashes(m_for_b)
    assert m_for_a.fn_map["g"].content_hash == m_for_b.fn_map["g"].content_hash, "for-binder created false SCC!"
    assert m_for_a.fn_map["i"].content_hash == m_for_b.fn_map["i"].content_hash, "caller hash diverged!"

    # 2. while scope collision regression
    m_w1 = k.parse_module("(mod w (fn f ((x i64) (y i64)) i64 () (while false (let x 5)) x))")
    m_w2 = k.parse_module("(mod w (fn f ((x i64) (y i64)) i64 () (while false (let y 5)) y))")
    k.check_module(m_w1); k.compute_content_hashes(m_w1)
    k.check_module(m_w2); k.compute_content_hashes(m_w2)
    assert m_w1.fn_map["f"].content_hash != m_w2.fn_map["f"].content_hash, "while scope leaked!"

    # 3. Non-finite float literal rejected cleanly
    try:
        k.parse_module("(mod infm (fn main () i64 () (let x 1e999) 0))")
        raise AssertionError("1e999 should be rejected")
    except k.KaryonError as e:
        assert e.diagnostics[0].code == "E_LEX"

    # 4. Early ret inside sub-expressions + INT64_MIN overflow-safe negative for step
    src_edge = """
    (mod edge
      (fn early_sub () i64 ()
        (let a (+ (do (ret 7) 2) 3))
        a)
      (fn early_let () i64 ()
        (let x (do (ret 9) 2))
        x)
      (fn min_step () i64 ()
        (mut cnt 0)
        (for (i -9223372036854775807 -9223372036854775808 -2)
          (set cnt (+ cnt 1)))
        cnt)
      (fn main () i64 (io)
        (print_i64 (early_sub))
        (print_i64 (early_let))
        (print_i64 (min_step))
        0))
    """
    with tempfile.TemporaryDirectory() as td:
        b = Path(td) / "edge_bin"
        k.build_binary(src_edge, b, tier="release")
        out = subprocess.run([str(b)], capture_output=True, text=True, check=True).stdout.strip().splitlines()
        assert out == ["7", "9", "1"], f"Unexpected edge output: {out}"

    # 5. CLI invalid subcommand returns JSON and exit 1
    p = subprocess.run([sys.executable, str(Path(__file__).parent / "karyon.py"), "boguscmd"], capture_output=True, text=True)
    assert p.returncode == 1
    err_obj = json.loads(p.stderr)
    assert err_obj["ok"] is False and err_obj["errors"][0]["code"] == "E_CLI"
    print("[PASS] Round 2 edge cases (for-binder alpha-inv, while scope, 1e999, early ret, INT64_MIN step, JSON CLI)")


def test_verify_swapped_slices_and_contradictory_prov():
    """Verify rejects swapped slices, multi-frame zstd injection, bool offsets, arch mismatch,
    bad stripped provenance, verifies unbuffered pread isolation, and accepts legacy v2.0 artifacts."""
    from compression import zstd
    src = """
    (mod sw
      (fn a () i64 () 1)
      (fn b () i64 () 2)
      (fn main () i64 (io) (print_i64 (+ (a) (b))) 0))
    """
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        bin_p = td_p / "sw_bin"
        k.build_binary(src, bin_p, tier="release")
        secs = k.read_elf64_sections(bin_p)

        # 0. Verify unbuffered os.pread in read_index_only / unfold_single_fn never touches .text byte range
        text_start = secs[".text"].sh_offset
        text_end = text_start + secs[".text"].sh_size
        orig_pread = k._pread_exact
        ranges: list[tuple[int, int]] = []

        def spy_pread(fd: int, offset: int, size: int) -> bytes:
            ranges.append((offset, offset + size))
            return orig_pread(fd, offset, size)

        k._pread_exact = spy_pread
        try:
            k.read_index_only(bin_p)
            k.unfold_single_fn(bin_p, "a")
        finally:
            k._pread_exact = orig_pread
        assert ranges and all(hi <= text_start or lo >= text_end for lo, hi in ranges), f"pread overlapped .text: {ranges}"

        # 1. Swap ast_offset / ast_zstd_len between a and b in .karyon.idx
        idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
        fa, fb = idx["functions"][0], idx["functions"][1]
        fa["ast_offset"], fb["ast_offset"] = fb["ast_offset"], fa["ast_offset"]
        fa["ast_zstd_len"], fb["ast_zstd_len"] = fb["ast_zstd_len"], fa["ast_zstd_len"]
        swapped_idx_f = td_p / "swapped.idx"
        swapped_idx_f.write_bytes(json.dumps(idx, separators=(",", ":")).encode("utf-8"))
        bin_sw = td_p / "sw_tampered"
        subprocess.run(["objcopy", "--update-section", f".karyon.idx={swapped_idx_f}", str(bin_p), str(bin_sw)], check=True, capture_output=True)
        assert k.verify_binary(bin_sw)["ok"] is False, "verify must reject swapped function slices!"

        # 2. Appended second zstd frame injection (B1 regression!)
        idx2 = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
        ast_data = secs[".karyon.ast"].data
        extra_frame = zstd.compress(b" ; EXTRA", level=12)
        f0 = idx2["functions"][0]
        cut = f0["ast_offset"] + f0["ast_zstd_len"]
        new_ast = ast_data[:cut] + extra_frame + ast_data[cut:]
        f0["ast_zstd_len"] += len(extra_frame)
        for fi in idx2["functions"][1:]:
            fi["ast_offset"] += len(extra_frame)
        prov2 = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
        prov2["ast_zstd_bytes"] = len(new_ast)
        (td_p / "mf.ast").write_bytes(new_ast)
        (td_p / "mf.idx").write_bytes(json.dumps(idx2, separators=(",", ":")).encode("utf-8"))
        (td_p / "mf.prov").write_bytes(json.dumps(prov2, separators=(",", ":")).encode("utf-8"))
        bin_mf = td_p / "mf_tampered"
        subprocess.run([
            "objcopy",
            "--update-section", f".karyon.ast={td_p / 'mf.ast'}",
            "--update-section", f".karyon.idx={td_p / 'mf.idx'}",
            "--update-section", f".karyon.prov={td_p / 'mf.prov'}",
            str(bin_p), str(bin_mf),
        ], check=True, capture_output=True)
        assert k.verify_binary(bin_mf)["ok"] is False, "verify must reject multi-frame zstd slice!"
        try:
            k.unfold_single_fn(bin_mf, "a")
            raise AssertionError("unfold must reject multi-frame zstd slice!")
        except k.KaryonError as e:
            assert e.diagnostics[0].code == "E_ELF"

        # 3. Boolean ast_offset: false rejected
        idx_bool = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
        idx_bool["functions"][0]["ast_offset"] = False
        (td_p / "bool.idx").write_bytes(json.dumps(idx_bool, separators=(",", ":")).encode("utf-8"))
        bin_bool = td_p / "bool_tampered"
        subprocess.run(["objcopy", "--update-section", f".karyon.idx={td_p / 'bool.idx'}", str(bin_p), str(bin_bool)], check=True, capture_output=True)
        assert k.verify_binary(bin_bool)["ok"] is False, "verify must reject bool ast_offset!"

        # 4. Contradictory provenance: ast_embedded: false and wrong target_arch
        prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
        prov["ast_embedded"] = False
        (td_p / "bad.prov").write_bytes(json.dumps(prov, separators=(",", ":")).encode("utf-8"))
        bin_pr = td_p / "prov_tampered"
        subprocess.run(["objcopy", "--update-section", f".karyon.prov={td_p / 'bad.prov'}", str(bin_p), str(bin_pr)], check=True, capture_output=True)
        assert k.verify_binary(bin_pr)["ok"] is False, "verify must reject contradictory ast_embedded: false!"

        prov_arch = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
        prov_arch["target_arch"] = "aarch64"
        (td_p / "arch.prov").write_bytes(json.dumps(prov_arch, separators=(",", ":")).encode("utf-8"))
        bin_arch = td_p / "arch_tampered"
        subprocess.run(["objcopy", "--update-section", f".karyon.prov={td_p / 'arch.prov'}", str(bin_p), str(bin_arch)], check=True, capture_output=True)
        assert k.verify_binary(bin_arch)["ok"] is False, "verify must reject mismatched target_arch!"

        # 5. Stripped binary with non-zero ast_zstd_bytes rejected
        b_strip = td_p / "stripped_ok"
        k.build_binary(src, b_strip, tier="release", embed_ast=False)
        st_prov = json.loads(k.read_elf64_sections(b_strip)[".karyon.prov"].data.decode("utf-8"))
        st_prov["ast_zstd_bytes"] = 321
        (td_p / "st_bad.prov").write_bytes(json.dumps(st_prov, separators=(",", ":")).encode("utf-8"))
        b_strip_bad = td_p / "stripped_bad"
        subprocess.run(["objcopy", "--update-section", f".karyon.prov={td_p / 'st_bad.prov'}", str(b_strip), str(b_strip_bad)], check=True, capture_output=True)
        assert k.verify_binary(b_strip_bad)["ok"] is False, "verify must reject stripped binary with ast_zstd_bytes > 0!"

        # 6. Historical v2.0 agent-demo binaries verify cleanly via legacy format 2.0 support
        art_dir = Path(__file__).parent / "agent_demo" / "artifacts"
        for name in ("metrics_bin", "metrics_v2", "coprime_bin"):
            art = art_dir / name
            if art.exists():
                vr = k.verify_binary(art)
                assert vr["ok"] is True and vr["legacy_format"] is True, f"Legacy artifact failed verify: {name} -> {vr}"
    print("[PASS] Verify rejects swapped/multi-frame/bool/arch/stripped tampering, isolates pread, and verifies v2.0 artifacts")


if __name__ == "__main__":
    test_alpha_equivalence_and_scope_collision_regression()
    test_mutual_recursion_scc_hashing()
    test_write_effect_and_contract_purity()
    test_float_scientific_roundtrip_and_nan_inequality()
    test_negative_step_for_loop_and_exhaustive_if_ret()
    test_tier0_contract_trap_and_tier1_no_ub_elision()
    test_tamper_detection_text_and_index()
    test_lazy_chromatin_unfold_patch_and_stripped_mode()
    test_round2_edge_cases_for_binder_float_ret_overflow_cli()
    test_verify_swapped_slices_and_contradictory_prov()
    print("\nALL 10 KARYON SOUNDNESS & REGRESSION TESTS PASSED!")
