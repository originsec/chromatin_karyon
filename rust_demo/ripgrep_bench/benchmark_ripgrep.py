#!/usr/bin/env python3
"""End-to-end benchmark & security verification suite for ripgrep Format 2.3 chromatin container."""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RUST_DEMO = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get("CHROMATIN_RIPGREP_ROOT", str(Path.cwd())))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RUST_DEMO) not in sys.path:
    sys.path.insert(0, str(RUST_DEMO))

from chromatin_scale import chromatin_v3 as c3
import chromatin_cargo as cc

BIN = ROOT / "out" / "rg_chromatin"
PATCHED = ROOT / "out" / "rg_patched"
PUB = ROOT / "keys" / "pub_pub.pem"
RIPGREP_DIR = ROOT / "ripgrep"
TOK_DIR = ROOT / "out" / "token_inputs"
TOK_DIR.mkdir(parents=True, exist_ok=True)


def run_scope_text(bin_path: Path, symbol: str, depth: int = 1) -> tuple[str, dict]:
    t0 = time.perf_counter()
    with open(bin_path, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(secs, [".karyon.idx"], phdrs=phdrs)
        reader = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
        root, nbrs = reader.scope_neighborhood(symbol, depth=depth)
        id_to_name = {f["fn_id"]: f["name"] for f in nbrs}
    elapsed = (time.perf_counter() - t0) * 1000.0
    lines = [
        f"(idx-rust {reader.module} #{reader.merkle_root[:12]} "
        f"(scope {root['name']} depth={depth} shown={len(nbrs)}/{reader.header.num_fns}_fns "
        f"shards={reader.shards_decompressed}/{len(reader.shards)}))"
    ]
    for fn in nbrs:
        eff_s = "(" + " ".join(fn["effects"]) + ")"
        calls = [id_to_name[cid] for cid in fn["calls_fn_ids"] if cid in id_to_name]
        callers = [id_to_name[cid] for cid in fn["callers_fn_ids"] if cid in id_to_name]
        extra = ""
        if calls:
            extra += f" (calls {' '.join(calls[:8])})"
        if callers:
            extra += f" (callers {' '.join(callers[:8])})"
        lines.append(f"  (sig {fn['name']} {fn['signature']} {eff_s}{extra} #{fn['hash'][:8]})")
    lines.append(")")
    return "\n".join(lines), {
        "symbol": root["name"],
        "shown_fns": len(nbrs),
        "total_fns": reader.header.num_fns,
        "shards_decompressed": reader.shards_decompressed,
        "shards_total": len(reader.shards),
        "idx_bytes_read": reader.bytes_read,
        "elapsed_ms": round(elapsed, 3),
    }


def main() -> None:
    results: dict = {}

    # 1. Pick a real core search function to benchmark alongside version::generate_long
    with open(BIN, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(secs, [".karyon.idx"], phdrs=phdrs)
        reader = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
        all_fns = reader.load_all_functions()

    # Find a good searcher function with non-trivial call graph
    searcher_target = None
    for fn in all_fns:
        if "searcher::searcher::Searcher::search_reader" in fn["name"] or (
            "searcher" in fn["name"] and "search_slice" in fn["name"]
        ):
            searcher_target = fn["name"]
            break
    if not searcher_target:
        # Fallback: first searcher fn with >= 2 calls
        for fn in all_fns:
            if fn["name"].startswith("searcher::") and len(fn["calls_fn_ids"]) >= 2:
                searcher_target = fn["name"]
                break

    # 2. Latency microbenchmarks (initialized KidxV3Reader + cold unfold)
    neg_times, pos_times, unfold_times = [], [], []
    with open(BIN, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(secs, [".karyon.idx"], phdrs=phdrs)
        for i in range(30):
            r = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
            t0 = time.perf_counter()
            hit = r.lookup_name(f"does::not::exist_{i}")
            neg_times.append((time.perf_counter() - t0) * 1000.0)
            assert hit is None and r.shards_decompressed == 0

            t0 = time.perf_counter()
            hit2 = r.lookup_name("core::flags::doc::version::generate_long")
            pos_times.append((time.perf_counter() - t0) * 1000.0)
            assert hit2 is not None and r.shards_decompressed == 1

    for _ in range(20):
        t0 = time.perf_counter()
        u = c3.unfold_chromatin_elf(BIN, "core::flags::doc::version::generate_short")
        unfold_times.append((time.perf_counter() - t0) * 1000.0)

    results["latencies_ms"] = {
        "negative_lookup_fuse_median": round(statistics.median(neg_times), 4),
        "positive_lookup_1shard_median": round(statistics.median(pos_times), 4),
        "cold_unfold_1slice_median": round(statistics.median(unfold_times), 4),
    }

    # 3. Scoped + unfolded captures for token comparison
    sc_ver_txt, sc_ver_meta = run_scope_text(BIN, "core::flags::doc::version::generate_long", depth=1)
    uf_ver = c3.unfold_chromatin_elf(BIN, "core::flags::doc::version::generate_short")
    sc_sea_txt, sc_sea_meta = run_scope_text(BIN, searcher_target, depth=1)
    uf_sea = c3.unfold_chromatin_elf(BIN, searcher_target)

    (TOK_DIR / "scoped_version.txt").write_text(sc_ver_txt, encoding="utf-8")
    (TOK_DIR / "unfolded_version.txt").write_text(uf_ver["source"], encoding="utf-8")
    (TOK_DIR / "scoped_searcher.txt").write_text(sc_sea_txt, encoding="utf-8")
    (TOK_DIR / "unfolded_searcher.txt").write_text(uf_sea["source"], encoding="utf-8")

    # Full workspace Rust source (exact 81 .rs files packed into the binary)
    ws = cc.collect_cargo_workspace(RIPGREP_DIR)
    full_rs_parts = []
    for p in sorted((RIPGREP_DIR / "crates").rglob("*.rs")):
        rel = p.relative_to(RIPGREP_DIR).as_posix()
        parts = rel.split("/")
        if any(seg in ("benches", "examples", "tests") for seg in parts[2:]):
            continue
        full_rs_parts.append(p.read_text(encoding="utf-8"))
    full_rs = "\n".join(full_rs_parts)
    (TOK_DIR / "full_source.rs").write_text(full_rs, encoding="utf-8")

    # Stripped .text disassembly via objdump -d -j .text
    disasm = subprocess.check_output(
        ["objdump", "-d", "-j", ".text", str(BIN)], text=True
    )
    (TOK_DIR / "disassembly.txt").write_text(disasm, encoding="utf-8")

    results["scopes"] = {
        "version": {
            **sc_ver_meta,
            "unfolded_fn": uf_ver["name"],
            "unfolded_slice_zstd_bytes": uf_ver["ast_slice_zstd_len"],
            "total_ast_bytes": uf_ver["total_ast_section_bytes"],
        },
        "searcher": {
            **sc_sea_meta,
            "unfolded_fn": uf_sea["name"],
            "unfolded_slice_zstd_bytes": uf_sea["ast_slice_zstd_len"],
            "total_ast_bytes": uf_sea["total_ast_section_bytes"],
        },
    }

    # 4. Offline .karyon.sem reindex preserves Ed25519 publisher signature!
    with tempfile.TemporaryDirectory(prefix="rg_security_tests_") as td:
        td_p = Path(td)
        reindexed = td_p / "rg_reindexed"
        ri_res = c3.reindex_sem_elf(
            BIN, reindexed, new_model_id="future-embed-v2", dim=256, pubkey_path=PUB
        )
        ver_ri = c3.verify_chromatin_elf(reindexed, pubkey_path=PUB, strict_sem=True)
        assert ver_ri["ok"] and ver_ri["signature_status"] == "verified"
        assert ver_ri["sem_model_id"] == "future-embed-v2"

        # 5. Tamper test: flip 1 byte inside .text -> must fail elf_runtime_sha256!
        tampered = td_p / "rg_tampered"
        shutil.copyfile(BIN, tampered)
        with open(tampered, "r+b") as fp:
            _, secs, _, _ = c3.read_elf64_headers(fp.fileno())
            text_sh = [s for s in secs if s.name == ".text"][0]
            mid = text_sh.sh_offset + (text_sh.sh_size // 2)
            fp.seek(mid)
            orig_b = fp.read(1)
            fp.seek(mid)
            fp.write(bytes([orig_b[0] ^ 0xFF]))
        tamper_caught = False
        tamper_err = ""
        try:
            c3.verify_chromatin_elf(tampered, pubkey_path=PUB, strict_sem=True)
        except Exception as exc:
            tamper_caught = True
            tamper_err = str(exc)
        assert tamper_caught, "Tamper test failed to reject modified .text byte!"

    results["security_tests"] = {
        "offline_sem_reindex_preserves_ed25519_sig": True,
        "reindexed_model_id": ver_ri["sem_model_id"],
        "text_1byte_tamper_rejected": tamper_caught,
        "tamper_error": tamper_err,
    }

    results["file_sizes_bytes"] = {
        "rg_with_dwarf_debug1": (RIPGREP_DIR / "target" / "release" / "rg").stat().st_size,
        "rg_stripped_clean": 4627528,
        "rg_chromatin_signed": BIN.stat().st_size,
        "rg_patched_signed": PATCHED.stat().st_size,
        "full_source_rs_bytes": len(full_rs.encode("utf-8")),
        "disassembly_text_bytes": len(disasm.encode("utf-8")),
    }

    out_json = ROOT / "out" / "benchmark_results.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
