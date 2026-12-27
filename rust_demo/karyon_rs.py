#!/usr/bin/env python3
"""
karyon_rs.py — Applying Karyon's 3-Section Self-Carrying ELF64 Container to Memory-Safe Rust.

Demonstrates that Karyon's non-ALLOC ELF64 container (.karyon.idx, .karyon.ast, .karyon.prov)
is language-agnostic: standard `rustc -C opt-level=3` produces a memory-safe native binary,
while Karyon's container adds a seekable chromatin interface index, per-function lazily
unfoldable zstd source slices, 256-bit SHA-256 function/Merkle hashes, SHF_ALLOC section-digest
verification, and source-less offline binary-to-binary rebuilds via `rustc`.

Scope: single-file Rust programs (top-level `fn` items plus optional module preamble).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import struct
import subprocess
import sys
import tempfile
import time
from compression import zstd
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import karyon as k  # Reuse unbuffered os.pread ELF64 reader, SHF_ALLOC digest, and single-frame zstd helper!

RUST_FORMAT_VERSION = "2.1-rust"
FN_HDR_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?:->\s*([^{]+?))?\s*\{"
)


@dataclass
class RustFnItem:
    name: str
    signature: str
    params: str
    ret: str
    unsafe_fn: bool
    has_unsafe_block: bool
    inferred_effects: list[str]
    source: str
    hash_hex: str = ""


def _strip_comments_ws(src: str) -> str:
    """Whitespace- and line-comment-normalized canonical form for content hashing."""
    lines = []
    for ln in src.splitlines():
        s = re.sub(r"//.*", "", ln).strip()
        if s:
            lines.append(re.sub(r"\s+", " ", s))
    return "\n".join(lines)


def _infer_rust_effects(fn_src: str, params: str) -> tuple[bool, list[str]]:
    """Heuristic static effect summary for agent interface inspection (not a formal Rust effect checker)."""
    effs: set[str] = set()
    if re.search(r"\b(?:println|print|eprintln|eprint)!\s*\(", fn_src):
        effs.add("io")
    if re.search(r"\b(?:vec!|Vec::|Box::|String::|format!)", fn_src):
        effs.add("alloc")
    if "&mut " in params or re.search(r"\bmut\s+[A-Za-z_]", params):
        effs.add("write")
    has_unsafe = bool(re.search(r"\bunsafe\s*\{", fn_src))
    if has_unsafe:
        effs.add("unsafe")
    return has_unsafe, sorted(effs)


def _skip_string_or_comment(src: str, i: int) -> int:
    n = len(src)
    if src.startswith("//", i):
        j = src.find("\n", i)
        return n if j == -1 else j + 1
    if src.startswith("/*", i):
        j = src.find("*/", i + 2)
        return n if j == -1 else j + 2
    if src[i] == '"':
        j = i + 1
        while j < n:
            if src[j] == "\\":
                j += 2
            elif src[j] == '"':
                return j + 1
            else:
                j += 1
        return n
    return i


def parse_rust_file(src: str) -> tuple[str, list[RustFnItem]]:
    """Split a single-file Rust program into (preamble, top-level fn items)."""
    n = len(src)
    i = 0
    depth = 0
    spans: list[tuple[int, int, re.Match[str]]] = []

    while i < n:
        nxt = _skip_string_or_comment(src, i)
        if nxt != i:
            i = nxt
            continue
        ch = src[i]
        if depth == 0:
            # Look for top-level fn header starting at line boundary or after whitespace
            m = FN_HDR_RE.match(src[i:])
            if m and (i == 0 or src[i - 1] in "\n\r \t;}"):
                # Include preceding #[...] attributes or /// doc comments attached to this fn
                start = i
                lines_before = src[:i].splitlines(keepends=True)
                back = 0
                for ln in reversed(lines_before):
                    st = ln.strip()
                    if st.startswith("#[") or st.startswith("///"):
                        back += len(ln)
                    else:
                        break
                start -= back
                # Walk to matching closing brace
                j = i + m.end() - 1  # points at '{'
                d = 0
                while j < n:
                    jn = _skip_string_or_comment(src, j)
                    if jn != j:
                        j = jn
                        continue
                    if src[j] == "{":
                        d += 1
                    elif src[j] == "}":
                        d -= 1
                        if d == 0:
                            j += 1
                            break
                    j += 1
                spans.append((start, j, m))
                i = j
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        i += 1

    if not spans:
        raise ValueError("No top-level Rust `fn` items found")

    preamble_parts: list[str] = []
    prev = 0
    fns: list[RustFnItem] = []
    for start, end, m in spans:
        gap = src[prev:start].strip()
        if gap:
            preamble_parts.append(gap)
        fn_src = src[start:end].strip()
        name = m.group(1)
        params = re.sub(r"\s+", " ", m.group(2).strip())
        ret = re.sub(r"\s+", " ", m.group(3).strip()) if m.group(3) else "()"
        unsafe_fn = bool(re.match(r"^(?:pub(?:\([^)]*\))?\s+)?unsafe\s+fn\b", src[i:])) or ("unsafe fn " in m.group(0))
        has_unsafe, effs = _infer_rust_effects(fn_src, params)
        if unsafe_fn and "unsafe" not in effs:
            effs = sorted([*effs, "unsafe"])
        sig = f"fn {name}({params}) -> {ret}"
        h = hashlib.sha256(_strip_comments_ws(fn_src).encode("utf-8")).hexdigest()
        fns.append(RustFnItem(name, sig, params, ret, unsafe_fn, has_unsafe, effs, fn_src, h))
        prev = end
    tail = src[prev:].strip()
    if tail:
        preamble_parts.append(tail)

    names = [f.name for f in fns]
    if len(names) != len(set(names)):
        raise ValueError(f"Duplicate top-level fn names: {names}")
    return "\n\n".join(preamble_parts), fns


def compute_rust_merkle(preamble: str, fns: list[RustFnItem]) -> str:
    payload = {
        "preamble_sha256": hashlib.sha256(_strip_comments_ws(preamble).encode("utf-8")).hexdigest(),
        "functions": sorted((f.name, f.hash_hex) for f in fns),
    }
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def get_rustc_version() -> str:
    res = subprocess.run(["rustc", "--version"], capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else "unknown"


def build_rust_binary(src: str, out_path: Path, module_name: str, opt_level: str = "3") -> dict[str, Any]:
    t0 = time.perf_counter()
    preamble, fns = parse_rust_file(src)
    merkle = compute_rust_merkle(preamble, fns)

    ast_blob = bytearray()
    fn_entries: list[dict[str, Any]] = []
    raw_total = 0

    pre_bytes = preamble.encode("utf-8")
    pre_zstd = zstd.compress(pre_bytes, level=12)
    pre_off = 0
    ast_blob.extend(pre_zstd)
    raw_total += len(pre_bytes)

    for f in fns:
        fb = f.source.encode("utf-8")
        fz = zstd.compress(fb, level=12)
        off = len(ast_blob)
        ast_blob.extend(fz)
        raw_total += len(fb)
        fn_entries.append({
            "name": f.name,
            "hash": f.hash_hex,
            "signature": f.signature,
            "params": f.params,
            "ret": f.ret,
            "unsafe": f.unsafe_fn or f.has_unsafe_block,
            "inferred_effects": f.inferred_effects,
            "ast_offset": off,
            "ast_zstd_len": len(fz),
        })

    opt_flags = [f"-C", f"opt-level={opt_level}", "-C", "target-cpu=native"]
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        rs_file = td_p / f"{module_name}.rs"
        clean_bin = td_p / "clean_rs_bin"
        rs_file.write_text(src, encoding="utf-8")
        res = subprocess.run(["rustc", *opt_flags, str(rs_file), "-o", str(clean_bin)], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"rustc failed:\n{res.stderr.strip()}")
        t_rustc = time.perf_counter()

        clean_secs = k.read_elf64_section_list(clean_bin)
        alloc_sha = k.hash_alloc_sections(clean_secs)
        clean_size = clean_bin.stat().st_size

        idx_payload = json.dumps({
            "format": RUST_FORMAT_VERSION,
            "language": "rust",
            "module": module_name,
            "merkle_root": merkle,
            "preamble_slice": {"ast_offset": pre_off, "ast_zstd_len": len(pre_zstd)},
            "order": [f.name for f in fns],
            "functions": fn_entries,
        }, separators=(",", ":")).encode("utf-8")

        prov_payload = json.dumps({
            "format": RUST_FORMAT_VERSION,
            "language": "rust",
            "module": module_name,
            "merkle_root": merkle,
            "alloc_sections_sha256": alloc_sha,
            "rustc": get_rustc_version(),
            "target_arch": platform.machine(),
            "opt_flags": opt_flags,
            "ast_embedded": True,
            "ast_raw_bytes": raw_total,
            "ast_zstd_bytes": len(ast_blob),
            "snapshot_uri": f"karyon+rust://merkle/{merkle}",
        }, separators=(",", ":")).encode("utf-8")

        idx_f, ast_f, prov_f = td_p / "k.idx", td_p / "k.ast", td_p / "k.prov"
        idx_f.write_bytes(idx_payload)
        ast_f.write_bytes(bytes(ast_blob))
        prov_f.write_bytes(prov_payload)

        obj_cmd = [
            "objcopy",
            "--add-section", f".karyon.prov={prov_f}", "--set-section-flags", ".karyon.prov=contents,readonly",
            "--add-section", f".karyon.idx={idx_f}", "--set-section-flags", ".karyon.idx=contents,readonly",
            "--add-section", f".karyon.ast={ast_f}", "--set-section-flags", ".karyon.ast=contents,readonly",
            str(clean_bin), str(out_path),
        ]
        res2 = subprocess.run(obj_cmd, capture_output=True, text=True)
        if res2.returncode != 0:
            raise RuntimeError(f"objcopy failed: {res2.stderr.strip()}")
        os.chmod(out_path, 0o755)
        t_pack = time.perf_counter()

    return {
        "ok": True,
        "output": str(out_path),
        "language": "rust",
        "module": module_name,
        "merkle_root": merkle,
        "alloc_sections_sha256": alloc_sha,
        "functions": {f.name: f.hash_hex for f in fns},
        "sizes": {
            "clean_elf_bytes": clean_size,
            "final_elf_bytes": out_path.stat().st_size,
            "disk_delta_bytes": out_path.stat().st_size - clean_size,
            "idx_bytes": len(idx_payload),
            "ast_raw_bytes": raw_total,
            "ast_zstd_bytes": len(ast_blob),
            "prov_bytes": len(prov_payload),
            "all_3_sections_bytes": len(idx_payload) + len(ast_blob) + len(prov_payload),
        },
        "timings_ms": {
            "rustc_ms": round((t_rustc - t0) * 1000, 2),
            "pack_ms": round((t_pack - t_rustc) * 1000, 2),
            "total_ms": round((t_pack - t0) * 1000, 2),
        },
    }


def format_agent_index(idx: dict[str, Any]) -> str:
    lines = [f"(idx-rust {idx['module']} #{idx['merkle_root'][:12]}"]
    for f in idx["functions"]:
        effs = " ".join(f["inferred_effects"])
        lines.append(f"  (sig {f['name']} ({f['params']}) -> {f['ret']} ({effs}) #{f['hash'][:8]})")
    lines[-1] += ")"
    return "\n".join(lines)


def verify_rust_binary(bin_path: Path) -> dict[str, Any]:
    sec_list, e_machine = k.read_elf64_section_list_with_machine(bin_path)
    secs = {s.name: s for s in sec_list}
    karyon_secs = [s for s in sec_list if s.name.startswith(".karyon.")]
    non_alloc_ok = len(karyon_secs) == len({s.name for s in karyon_secs}) and all((s.sh_flags & k.SHF_ALLOC) == 0 for s in karyon_secs)
    prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
    idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
    ast_bytes = secs[".karyon.ast"].data
    alloc_ok = k.hash_alloc_sections(sec_list) == prov.get("alloc_sections_sha256")
    arch_ok = k.ELF_MACHINE_NAMES.get(e_machine) == prov.get("target_arch")

    # Verify exact single-frame contiguous partition of preamble + per-fn slices
    slices_to_check = [("__preamble__", idx["preamble_slice"]["ast_offset"], idx["preamble_slice"]["ast_zstd_len"])] + [
        (f["name"], f["ast_offset"], f["ast_zstd_len"]) for f in idx["functions"]
    ]
    slices_to_check.sort(key=lambda x: x[1])
    covered = 0
    raw_sum = 0
    parts: dict[str, str] = {}
    slices_ok = True
    for nm, off, zlen in slices_to_check:
        if not k._is_strict_int(off) or not k._is_strict_int(zlen) or off != covered or zlen <= 0 or off + zlen > len(ast_bytes):
            slices_ok = False
            break
        covered += zlen
        raw = k.decompress_single_zstd_frame(ast_bytes[off : off + zlen])
        raw_sum += len(raw)
        parts[nm] = raw.decode("utf-8")
    if covered != len(ast_bytes) or raw_sum != prov.get("ast_raw_bytes") or len(ast_bytes) != prov.get("ast_zstd_bytes"):
        slices_ok = False

    reconstructed = "\n\n".join([parts["__preamble__"]] + [parts[n] for n in idx["order"] if parts.get(n)]).strip()
    preamble, fns = parse_rust_file(reconstructed)
    recomputed_merkle = compute_rust_merkle(preamble, fns)
    merkle_ok = recomputed_merkle == prov.get("merkle_root") == idx.get("merkle_root")
    idx_ok = [f.hash_hex for f in fns] == [fi["hash"] for fi in idx["functions"]] and [f.name for f in fns] == idx["order"]
    overall_ok = non_alloc_ok and alloc_ok and arch_ok and slices_ok and merkle_ok and idx_ok
    return {
        "ok": overall_ok,
        "format": prov.get("format"),
        "non_alloc_flags_ok": non_alloc_ok,
        "alloc_sections_digest_ok": alloc_ok,
        "target_arch_ok": arch_ok,
        "slices_single_frame_ok": slices_ok,
        "ast_merkle_verified": merkle_ok,
        "idx_matches_ast": idx_ok,
        "merkle_root": prov.get("merkle_root"),
    }


def patch_rust_binary(bin_path: Path, target: str, patch_fn_src: str, out_path: Path) -> dict[str, Any]:
    idx, prov = k.read_index_only(bin_path)
    assert idx is not None
    entry = k.find_fn_entry(idx, target)
    _, new_fns = parse_rust_file(patch_fn_src)
    if len(new_fns) != 1:
        raise ValueError("Patch must contain exactly one Rust `fn` item")
    new_fn = new_fns[0]

    secs = k.read_elf64_sections(bin_path)
    ast_bytes = secs[".karyon.ast"].data
    pre_s = idx["preamble_slice"]
    preamble = k.decompress_single_zstd_frame(ast_bytes[pre_s["ast_offset"] : pre_s["ast_offset"] + pre_s["ast_zstd_len"]]).decode("utf-8")
    fn_srcs: dict[str, str] = {}
    for fi in idx["functions"]:
        fn_srcs[fi["name"]] = k.decompress_single_zstd_frame(ast_bytes[fi["ast_offset"] : fi["ast_offset"] + fi["ast_zstd_len"]]).decode("utf-8")

    order = list(idx["order"])
    if new_fn.name != entry["name"]:
        order = [new_fn.name if n == entry["name"] else n for n in order]
        fn_srcs.pop(entry["name"], None)
    fn_srcs[new_fn.name] = new_fn.source

    full_src = "\n\n".join(([preamble] if preamble else []) + [fn_srcs[n] for n in order]) + "\n"
    return build_rust_binary(full_src, out_path, module_name=idx["module"])


def main() -> None:
    ap = argparse.ArgumentParser(description="Karyon self-carrying ELF64 container applied to Rust")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_b = sub.add_parser("build")
    p_b.add_argument("file")
    p_b.add_argument("-o", "--output", required=True)

    p_i = sub.add_parser("inspect")
    p_i.add_argument("binary")
    p_i.add_argument("--agent", action="store_true")

    p_u = sub.add_parser("unfold")
    p_u.add_argument("binary")
    p_u.add_argument("target")

    p_v = sub.add_parser("verify")
    p_v.add_argument("binary")

    p_p = sub.add_parser("patch")
    p_p.add_argument("binary")
    p_p.add_argument("target")
    p_p.add_argument("patch_file")
    p_p.add_argument("-o", "--output", required=True)

    args = ap.parse_args()
    if args.cmd == "build":
        p = Path(args.file)
        print(json.dumps(build_rust_binary(p.read_text(encoding="utf-8"), Path(args.output), p.stem), indent=2))
    elif args.cmd == "inspect":
        idx, prov = k.read_index_only(Path(args.binary))
        assert idx is not None
        if args.agent:
            print(format_agent_index(idx))
        else:
            print(json.dumps({"index": idx, "provenance": prov}, indent=2))
    elif args.cmd == "unfold":
        print(json.dumps(k.unfold_single_fn(Path(args.binary), args.target), indent=2))
    elif args.cmd == "verify":
        res = verify_rust_binary(Path(args.binary))
        print(json.dumps(res, indent=2))
        if not res["ok"]:
            sys.exit(1)
    elif args.cmd == "patch":
        patch_src = Path(args.patch_file).read_text(encoding="utf-8")
        print(json.dumps(patch_rust_binary(Path(args.binary), args.target, patch_src, Path(args.output)), indent=2))


if __name__ == "__main__":
    main()
