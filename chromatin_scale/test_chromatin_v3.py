#!/usr/bin/env python3
"""Comprehensive P0/P1 regression test suite for Scaled Chromatin Containers (Format 2.3):
- 12-bit 3-wise Binary Fuse Filter (Graf & Lemire) + canonical header checks
- Real `kterm` Karyon module under strict `profile="karyon"` (alpha-normalized SCC re-check!)
- Placeholder / forged hash rejection (cannot pack/verify/sign with bogus hash!)
- Complete ELF runtime-plane digest (e_entry + PT_LOAD + all Phdrs + outside-PT_LOAD check)
- Ed25519 provenance signing, simultaneous-replacement rejection, reindex-sem survival
- Corrupted optional `.karyon.sem` quarantine & recovery via `reindex-sem`
- Zstd skippable-frame rejection, non-minimal ULEB128 rejection, exclusive 0600 keygen
- 1,000-record multi-shard lookup & AST MinHash clone detection (incl. cluster reporting)
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "kterm"))

from chromatin_scale.binary_fuse import BinaryFuse12
from chromatin_scale.chromatin_v3 import (
    ChromatinError,
    KidxV3Reader,
    _get_uvar,
    _pread_exact,
    _sections_by_unique_name,
    _zstd_decompress_single,
    decode_ksem,
    encode_kast,
    generate_ed25519_keypair,
    minhash_clones,
    pack_chromatin_v3_elf,
    read_elf64_headers,
    reindex_sem_elf,
    search_chromatin_elf,
    sign_chromatin_elf,
    unfold_chromatin_elf,
    verify_chromatin_elf,
)


def _build_minimal_elf(out_path: Path) -> Path:
    c_src = out_path.with_suffix(".c")
    c_src.write_text('#include <stdio.h>\nint main(void){ puts("ok"); return 0; }\n')
    proc = subprocess.run(
        ["clang", "-O2", str(c_src), "-o", str(out_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    c_src.unlink()
    return out_path


def test_binary_fuse_and_wire_primitives() -> None:
    for n in (0, 1, 2, 7, 39, 500, 5000):
        keys = [f"fn_symbol_{i}" for i in range(n)]
        bf = BinaryFuse12.build(keys)
        raw = bf.to_bytes()
        bf2 = BinaryFuse12.from_bytes(raw)
        for k in keys:
            assert bf2.contains(k), f"False negative at n={n} key={k}"
        if n >= 500:
            neg = 20_000
            fps = sum(1 for i in range(neg) if bf2.contains(f"missing_key_{i}"))
            fpr = fps / neg
            assert fpr < 0.0015, f"High FPR {fpr:.5f} at n={n}"
            bpk = len(raw) / n
            limit = 2.5 if n < 5000 else 2.1
            assert bpk < limit, f"Large filter {bpk:.2f} B/key at n={n}"

    # Reject invalid magic
    try:
        BinaryFuse12.from_bytes(b"NOPE" + b"\x00" * 30)
        raise AssertionError("Should reject invalid magic")
    except ValueError:
        pass

    # Reject zstd skippable frame (P0-4 gate)
    skippable = struct.pack("<II", 0x184D2A50, 0)
    try:
        _zstd_decompress_single(skippable)
        raise AssertionError("Must reject zstd skippable frame")
    except ChromatinError as exc:
        assert "standard RFC 8878" in exc.message

    # Reject non-minimal ULEB128 (P1-6 gate)
    try:
        _get_uvar(bytes([0x80, 0x00]), 0)
        raise AssertionError("Must reject non-minimal ULEB128")
    except ChromatinError as exc:
        assert "Non-minimal" in exc.message

    print("[PASS] test_binary_fuse_and_wire_primitives")


def test_kterm_real_elf_strict_karyon_profile() -> None:
    import ksc

    kterm_src = (REPO / "kterm" / "kterm.krn").read_text()
    mod = ksc.parse_module(kterm_src)
    ksc.check_module(mod)
    ksc.hash_module(mod)

    fns_meta = []
    fn_sources: dict[str, bytes] = {}
    for f in mod.functions:
        canon = f.canonical.encode("utf-8")
        fn_sources[f.name] = canon
        fns_meta.append(
            {
                "name": f.name,
                "hash": f.hash_hex,
                "signature": f"(fn {f.name} ... -> {f.ret})",
                "params": [[p, t] for p, t in f.params],
                "ret": f.ret,
                "effects": sorted(f.effects),
                "pre": [ksc.format_sexpr(c) for c in f.pre],
                "post": [ksc.format_sexpr(c) for c in f.post],
                "calls_fns": sorted(f.calls_fns),
                "calls_externs": sorted(f.calls_externs),
            }
        )
    exts_meta = [
        {
            "name": e.name,
            "c_symbol": e.c_sym,
            "params": [[p, t] for p, t in e.params],
            "ret": e.ret,
            "effects": sorted(e.effects),
        }
        for e in mod.externs
    ]
    pre_src = "\n".join(e.canonical for e in mod.externs).encode("utf-8")

    with tempfile.TemporaryDirectory(prefix="chromatin_v3_test_") as td:
        td_p = Path(td)
        base_elf = _build_minimal_elf(td_p / "base_elf")
        packed_elf = td_p / "kterm_v3"

        # 1. Pack & verify under STRICT profile="karyon" (full module re-parse/re-hash!)
        info = pack_chromatin_v3_elf(
            base_elf=base_elf,
            out_elf=packed_elf,
            module=mod.name,
            language="karyon",
            profile="karyon",
            functions=fns_meta,
            fn_sources_by_name=fn_sources,
            externs=exts_meta,
            preamble_source=pre_src,
            shard_size=16,
            use_ast_dict=True,
            ast_dict_size=2048,
            include_sem=True,
        )
        assert info["ast_dict_used"]
        assert info["ast_section_bytes"] < info["ast_plain_zstd_bytes"]
        assert info["num_shards"] == 3

        ver = verify_chromatin_elf(packed_elf)
        assert ver["ok"] is True
        assert ver["profile"] == "karyon"
        assert ver["outside_pt_load_ok"] is True
        assert ver["elf_runtime_digest_ok"] is True
        assert ver["ast_bytes_verified"] is True
        assert ver["language_identity_verified"] is True
        assert ver["sem_status"] == "verified"
        assert ver["signature_status"] == "absent"

        # 2. P0-1 regression gate: bogus placeholder hash MUST fail under profile="karyon"!
        bad_meta = [dict(f) for f in fns_meta]
        bad_meta[0]["hash"] = "0" * 64
        try:
            pack_chromatin_v3_elf(
                base_elf=base_elf,
                out_elf=td_p / "bad_karyon",
                module=mod.name,
                language="karyon",
                profile="karyon",
                functions=bad_meta,
                fn_sources_by_name=fn_sources,
                externs=exts_meta,
                preamble_source=pre_src,
            )
            raise AssertionError("Placeholder hash must be rejected under profile='karyon'")
        except ChromatinError as exc:
            assert "alpha-normalized hash mismatch" in exc.message

        # 3. Lazy single-shard unfold (verifies raw_sha256 + raw_len automatically!)
        unf = unfold_chromatin_elf(packed_elf, "default_bg")
        assert unf["source"] == fn_sources["default_bg"].decode("utf-8")
        assert unf["shards_decompressed"] == 1
        assert unf["ast_slice_zstd_len"] < 42
        unf_hash = unfold_chromatin_elf(packed_elf, unf["hash"][:8])
        assert unf_hash["name"] == "default_bg"

        # 4. O(1) negative lookup via Binary Fuse touches 0 shards; multi-shard --scope BFS works
        with open(packed_elf, "rb", buffering=0) as fp:
            _, secs, phdrs, _ = read_elf64_headers(fp.fileno())
            by_name = _sections_by_unique_name(secs, (".karyon.idx",), phdrs=phdrs)
            rd = KidxV3Reader(fp.fileno(), by_name[".karyon.idx"])
            assert rd.lookup_name("definitely_nonexistent_fn_xyz") is None
            assert rd.shards_decompressed == 0
            root, neigh = rd.scope_neighborhood("sgr_apply", depth=1)
            assert root["name"] == "sgr_apply"
            neigh_names = {f["name"] for f in neigh}
            assert {"default_bg", "default_fg", "ansi16_rgb", "csi_dispatch"}.issubset(neigh_names)

        # 5. Epigenetic search + model-drift fallback (without decoding full KSEM on mismatch!)
        sr1 = search_chromatin_elf(packed_elf, "background color theme", top_k=5)
        assert "default_bg" in [r["name"] for r in sr1["results"][:3]]

        sr_fb = search_chromatin_elf(
            packed_elf,
            "background color theme",
            top_k=5,
            caller_model_id="future-embedder-2031-v9",
        )
        assert sr_fb["mode"].startswith("fallback-model-mismatch")
        assert sr_fb["sem_bytes_read"] <= 320, "Model mismatch should only probe KSEM header"
        assert "default_bg" in [r["name"] for r in sr_fb["results"][:3]]

        # 6. Absent .karyon.sem MUST report sem_status == "absent" (never "verified"!)
        no_sem = td_p / "kterm_no_sem"
        pack_chromatin_v3_elf(
            base_elf=base_elf,
            out_elf=no_sem,
            module=mod.name,
            language="karyon",
            profile="karyon",
            functions=fns_meta,
            fn_sources_by_name=fn_sources,
            externs=exts_meta,
            preamble_source=pre_src,
            include_sem=False,
        )
        ver_ns = verify_chromatin_elf(no_sem)
        assert ver_ns["sem_status"] == "absent"

        # 7. Packed fixture still executes cleanly
        run_out = subprocess.run([str(packed_elf)], capture_output=True, text=True)
        assert run_out.returncode == 0 and run_out.stdout.strip() == "ok"

    print(
        f"[PASS] test_kterm_real_elf_strict_karyon_profile "
        f"(ast {info['ast_plain_zstd_bytes']}B -> {info['ast_section_bytes']}B with dict, "
        f"idx={info['idx_bytes']}B, sem={info['sem_bytes']}B)"
    )


def test_ed25519_signing_forgery_and_sem_recovery() -> None:
    """Test Ed25519 signing, keygen 0600, forgery rejection, e_entry hijack, & corrupt-sem reindex."""
    with tempfile.TemporaryDirectory(prefix="chromatin_sig_test_") as td:
        td_p = Path(td)
        base = _build_minimal_elf(td_p / "base")
        packed = td_p / "packed"
        signed = td_p / "signed"
        reindexed = td_p / "signed_reindexed"

        priv_a = td_p / "publisher.priv.pem"
        pub_a = td_p / "publisher.pub.pem"
        priv_b = td_p / "attacker.priv.pem"
        pub_b = td_p / "attacker.pub.pem"
        kid_a = generate_ed25519_keypair(priv_a, pub_a)
        generate_ed25519_keypair(priv_b, pub_b)
        assert stat.S_IMODE(os.stat(priv_a).st_mode) == 0o600
        # Exclusive creation rejects overwrite
        try:
            generate_ed25519_keypair(priv_a, td_p / "pub2.pem")
            raise AssertionError("keygen must refuse overwriting existing privkey")
        except ChromatinError as exc:
            assert exc.code == "E_SIGN"

        src_a = b"(fn score ((x i64)) i64 () (* x 2))"
        src_b = b"(fn main () i64 () (score 10))"
        fns = [
            {"name": "score", "params": [["x", "i64"]], "ret": "i64", "effects": [], "calls_fns": []},
            {"name": "main", "params": [], "ret": "i64", "effects": [], "calls_fns": ["score"]},
        ]
        pack_chromatin_v3_elf(
            base_elf=base,
            out_elf=packed,
            module="sigdemo",
            language="synthetic",
            profile="raw-bytes",
            functions=fns,
            fn_sources_by_name={"score": src_a, "main": src_b},
            include_sem=True,
        )

        # Unsigned fails --pubkey
        try:
            verify_chromatin_elf(packed, pubkey_path=pub_a)
            raise AssertionError("Unsigned binary must fail --pubkey")
        except ChromatinError as exc:
            assert exc.code == "E_SIG"

        # Sign & verify
        sres = sign_chromatin_elf(packed, priv_a, signed)
        assert sres["ok"] and sres["key_id"] == kid_a
        vres = verify_chromatin_elf(signed, pubkey_path=pub_a)
        assert vres["signature_status"] == "verified" and vres["signature_key_id"] == kid_a

        # Corrupt .karyon.sem -> strict verify catches it, non-strict quarantines it,
        # and reindex-sem recovers while PRESERVING publisher's Ed25519 signature!
        corrupt_sem = td_p / "corrupt_sem"
        shutil.copy2(signed, corrupt_sem)
        with open(corrupt_sem, "r+b") as fp:
            _, secs, _, _ = read_elf64_headers(fp.fileno())
            sem_sh = [s for s in secs if s.name == ".karyon.sem"][0]
            fp.seek(sem_sh.sh_offset + sem_sh.sh_size - 1)
            b0 = fp.read(1)
            fp.seek(sem_sh.sh_offset + sem_sh.sh_size - 1)
            fp.write(bytes([b0[0] ^ 0xFF]))
        try:
            verify_chromatin_elf(corrupt_sem, pubkey_path=pub_a, strict_sem=True)
            raise AssertionError("Strict verify must catch corrupted .karyon.sem")
        except ChromatinError:
            pass
        qver = verify_chromatin_elf(corrupt_sem, pubkey_path=pub_a, strict_sem=False)
        assert qver["signature_status"] == "verified" and qver["sem_status"] == "invalid_ignored"

        # Reindex recovers .karyon.sem AND preserves publisher signature!
        ri = reindex_sem_elf(
            corrupt_sem, reindexed, new_model_id="simhash-tf-v1-512b", dim=512, pubkey_path=pub_a
        )
        assert ri["ok"] and ri["signature_status"] == "verified"
        vres_re = verify_chromatin_elf(reindexed, pubkey_path=pub_a, strict_sem=True)
        assert vres_re["signature_status"] == "verified" and vres_re["sem_status"] == "verified"

        # Simultaneous-replacement forgery signed by attacker key fails publisher pubkey
        forged_src = b"(fn score ((x i64)) i64 () (* x 999))"
        forged = td_p / "forged"
        forged_signed = td_p / "forged_signed"
        pack_chromatin_v3_elf(
            base_elf=_build_minimal_elf(td_p / "forged_base"),
            out_elf=forged,
            module="sigdemo",
            language="synthetic",
            profile="raw-bytes",
            functions=fns,
            fn_sources_by_name={"score": forged_src, "main": src_b},
            include_sem=True,
        )
        sign_chromatin_elf(forged, priv_b, forged_signed)
        assert verify_chromatin_elf(forged_signed)["signature_status"] == "present_unverified"
        try:
            verify_chromatin_elf(forged_signed, pubkey_path=pub_a)
            raise AssertionError("Attacker-signed binary must fail publisher pubkey")
        except ChromatinError as exc:
            assert exc.code == "E_SIG"

        # ELF e_entry hijack caught by elf_runtime_sha256
        hijacked = td_p / "hijacked"
        shutil.copy2(signed, hijacked)
        with open(hijacked, "r+b") as fp:
            fp.seek(24)
            b0 = fp.read(1)
            fp.seek(24)
            fp.write(bytes([b0[0] ^ 0x01]))
        try:
            verify_chromatin_elf(hijacked, pubkey_path=pub_a)
            raise AssertionError("e_entry hijack must fail elf_runtime_sha256")
        except ChromatinError as exc:
            assert "elf_runtime_sha256" in exc.message

    print("[PASS] test_ed25519_signing_forgery_and_sem_recovery")


def test_minhash_clone_detection_and_sharding() -> None:
    with tempfile.TemporaryDirectory(prefix="chromatin_scale_test_") as td:
        td_p = Path(td)
        base_elf = _build_minimal_elf(td_p / "base")
        out_elf = td_p / "bin_1k"

        fns = []
        srcs: dict[str, bytes] = {}
        for i in range(1000):
            name = f"mod_{i // 50:02d}_worker_{i:04d}"
            if i in (42, 777):
                body = (
                    f"(fn {name} ((buf buf_u8) (n i64)) i64 (write) "
                    f"(mut acc 0) (for (k 0 n) (let v (u82i (get buf k))) "
                    f"(set acc (bxor (shl acc 3) (+ v {17 if i == 42 else 19}))) "
                    f"(put buf k (i2u8 (band acc 255)))) acc)"
                )
            else:
                body = (
                    f"(fn {name} ((x i64) (y i64)) i64 () "
                    f"(let t (+ (* x {(i % 97) + 3}) (- y {(i % 41) + 1}))) "
                    f"(band (bxor t {(i * 13) & 0xFFF}) 65535))"
                )
            raw = body.encode("utf-8")
            srcs[name] = raw
            fns.append(
                {
                    "name": name,
                    "params": [["x", "i64"], ["y", "i64"]],
                    "ret": "i64",
                    "effects": ["write"] if i in (42, 777) else [],
                    "calls_fns": [f"mod_{(i + 1) // 50:02d}_worker_{i + 1:04d}"] if i < 999 else [],
                }
            )

        info = pack_chromatin_v3_elf(
            base_elf=base_elf,
            out_elf=out_elf,
            module="scale1k",
            language="synthetic",
            profile="raw-bytes",
            functions=fns,
            fn_sources_by_name=srcs,
            shard_size=64,
            use_ast_dict=True,
            ast_dict_size=2048,
            include_sem=True,
        )
        assert info["num_shards"] == 16
        assert verify_chromatin_elf(out_elf)["ok"] is True

        u = unfold_chromatin_elf(out_elf, "mod_15_worker_0777")
        assert u["shards_decompressed"] == 1 and u["total_shards"] == 16

        with open(out_elf, "rb", buffering=0) as fp:
            fd = fp.fileno()
            _, secs, phdrs, _ = read_elf64_headers(fd)
            by_name = _sections_by_unique_name(secs, (".karyon.idx", ".karyon.sem"), phdrs=phdrs)
            rd = KidxV3Reader(fd, by_name[".karyon.idx"])
            ksem = decode_ksem(
                _pread_exact(fd, by_name[".karyon.sem"].sh_offset, by_name[".karyon.sem"].sh_size)
            )
            assert ksem.minhash is not None
            cl = minhash_clones(ksem.minhash, threshold=0.625)
            clone_names = {
                tuple(sorted((rd.get_fn_by_id(a)["name"], rd.get_fn_by_id(b)["name"])))
                for a, b, _ in cl["pairs"]
            }
            assert ("mod_00_worker_0042", "mod_15_worker_0777") in clone_names

    print(
        f"[PASS] test_minhash_clone_detection_and_sharding "
        f"(1,000 records / 16 shards: ast {info['ast_plain_zstd_bytes']}B -> {info['ast_section_bytes']}B)"
    )


def test_tiny_kernel_auto_skips_dict() -> None:
    samples = [
        b"(fn a ((x i64)) i64 () (+ x 1))",
        b"(fn b ((x i64)) i64 () (* x 2))",
        b"(fn main () i64 () (b (a 5)))",
    ]
    k = encode_kast(samples, use_dict=True)
    assert k.used_dict is False and len(k.section_bytes) == k.plain_zstd_bytes
    print("[PASS] test_tiny_kernel_auto_skips_dict")


if __name__ == "__main__":
    test_binary_fuse_and_wire_primitives()
    test_tiny_kernel_auto_skips_dict()
    test_kterm_real_elf_strict_karyon_profile()
    test_ed25519_signing_forgery_and_sem_recovery()
    test_minhash_clone_detection_and_sharding()
    print("\nALL FORMAT 2.3 CHROMATIN P0/P1 TESTS PASSED.")
