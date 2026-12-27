#!/usr/bin/env python3
"""
karyon_rattle.py — Proof-and-Genome-Carrying ELF64 Container Combining Karyon + Anthropic's Rattle/AnTT.

Demonstrates how Rattle's build-time formal verification (`requires`/`ensures` + AnTT proof checker)
and Karyon's deployed-binary chromatin container compose into a 4-section non-ALLOC ELF64 binary:
  .karyon.idx   — Chromatin interface index: Rattle signatures, #[total], requires/ensures,
                  panics_only_if, 256-bit hashes, and byte pointers into .karyon.ast + .karyon.proof
  .karyon.ast   — Per-function independently zstd-compressed Rattle (.rt) source slices
  .karyon.proof — Per-module independently zstd-compressed AnTT (.antt) spec & proof slices
  .karyon.prov  — SHF_ALLOC SHA-256 digest, AST + Proof Merkle roots, and AnTT check verdict

Scope note: Bootstrapping the full 5-stage self-hosted `rattle` compiler takes 4–6 hours (32 GiB RAM).
This prototype runs Anthropic's REAL compiled `antt` proof assistant (`antt check`) to gate builds,
verifications (`verify --recheck-proofs`), and patches (`patch`), while lowering contract-stripped
Rattle bodies through `rustc -C opt-level=3 -C target-cpu=native` for native x86_64 codegen.
Therefore, `.antt` proofs are genuinely machine-checked by AnTT, while MIR-to-x86_64 lowering
refinement is NOT proved here (that requires the full bootstrapped Rattle backend).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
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
import karyon as k  # Reuse unbuffered os.pread ELF64 reader, SHF_ALLOC digest, and single-frame zstd!

RATTLE_FORMAT_VERSION = "2.1-rattle"
DEFAULT_ANTT_BIN = Path(os.environ.get("ANTT_BIN", "/tmp/rattle_upstream/antt/target/release/antt"))
DEFAULT_ANTT_STD = Path(os.environ.get("ANTT_STD", "/tmp/rattle_upstream/antt/lib"))

FN_START_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?:->\s*([^\n{]+?))?\s*(?=\n|\{)"
)
CLAUSE_KW_RE = re.compile(r"^\s*(requires|ensures|total_if|panics_only_if)(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*\{")


@dataclass
class RattleFnItem:
    name: str
    params: str
    ret: str
    is_total: bool
    requires: list[str]
    ensures: list[str]
    panics_only_if: list[str]
    source: str
    rust_source: str
    hash_hex: str = ""


def _norm_ws(src: str) -> str:
    lines = []
    for ln in src.splitlines():
        s = re.sub(r"//.*", "", ln).strip()
        if s:
            lines.append(re.sub(r"\s+", " ", s))
    return "\n".join(lines)


def _skip_str_or_comment(src: str, i: int) -> int:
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


def _read_braced(src: str, brace_pos: int) -> tuple[str, int]:
    """Read `{ ... }` starting at brace_pos and return (inner_text, pos_after_closing_brace)."""
    n = len(src)
    assert src[brace_pos] == "{"
    j = brace_pos
    d = 0
    while j < n:
        jn = _skip_str_or_comment(src, j)
        if jn != j:
            j = jn
            continue
        if src[j] == "{":
            d += 1
        elif src[j] == "}":
            d -= 1
            if d == 0:
                return src[brace_pos + 1 : j].strip(), j + 1
        j += 1
    raise ValueError("Unclosed '{' in Rattle source")


def parse_rattle_file(src: str) -> tuple[str, list[RattleFnItem]]:
    """Parse a single-file Rattle `.rt` module into (preamble, RattleFnItems with lowered Rust bodies)."""
    n = len(src)
    i = 0
    depth = 0
    spans: list[tuple[int, int, RattleFnItem]] = []

    while i < n:
        nxt = _skip_str_or_comment(src, i)
        if nxt != i:
            i = nxt
            continue
        ch = src[i]
        if depth == 0:
            m = FN_START_RE.match(src[i:])
            if m and (i == 0 or src[i - 1] in "\n\r \t;}"):
                # Walk backwards over attached #[...] and /// lines
                start = i
                is_total = False
                kept_attrs: list[str] = []
                for ln in reversed(src[:i].splitlines(keepends=True)):
                    st = ln.strip()
                    if st.startswith("#[") or st.startswith("///"):
                        start -= len(ln)
                        if st == "#[total]":
                            is_total = True
                        else:
                            kept_attrs.append(ln)
                    else:
                        break
                kept_attrs.reverse()

                name = m.group(1)
                params = re.sub(r"\s+", " ", m.group(2).strip())
                ret = re.sub(r"\s+", " ", m.group(3).strip()) if m.group(3) else "()"
                # Scan contract clauses (`requires { ... }`, `ensures [lbl] { ... }`, `panics_only_if { ... }`) until body `{`
                cur = i + m.end()
                reqs: list[str] = []
                enss: list[str] = []
                panics: list[str] = []
                while cur < n:
                    while cur < n and src[cur].isspace():
                        cur += 1
                    cm = CLAUSE_KW_RE.match(src[cur:])
                    if cm:
                        kind = cm.group(1)
                        bpos = cur + cm.end() - 1
                        inner, cur = _read_braced(src, bpos)
                        inner = re.sub(r"\s+", " ", inner)
                        if kind == "requires":
                            reqs.append(inner)
                        elif kind == "ensures":
                            enss.append(inner)
                        elif kind == "panics_only_if":
                            panics.append(inner)
                    else:
                        break
                if cur >= n or src[cur] != "{":
                    raise ValueError(f"Expected function body '{{' for fn {name}")
                body_inner, end = _read_braced(src, cur)
                fn_src = src[start:end].strip()
                hdr_sig = m.group(0).strip()
                rust_fn = ("".join(kept_attrs) + f"{hdr_sig} {{\n{body_inner}\n}}").strip()
                h = hashlib.sha256(_norm_ws(fn_src).encode("utf-8")).hexdigest()
                item = RattleFnItem(name, params, ret, is_total, reqs, enss, panics, fn_src, rust_fn, h)
                spans.append((start, end, item))
                i = end
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        i += 1

    if not spans:
        raise ValueError("No top-level Rattle `fn` items found")

    preamble_parts: list[str] = []
    prev = 0
    fns: list[RattleFnItem] = []
    for start, end, item in spans:
        gap = src[prev:start].strip()
        if gap:
            preamble_parts.append(gap)
        fns.append(item)
        prev = end
    tail = src[prev:].strip()
    if tail:
        preamble_parts.append(tail)
    return "\n\n".join(preamble_parts), fns


def run_antt_check(proof_files: dict[str, str], antt_bin: Path = DEFAULT_ANTT_BIN, std_dir: Path = DEFAULT_ANTT_STD) -> dict[str, Any]:
    """Run Anthropic's real `antt check` binary over the provided `.antt` modules in a clean temp project."""
    if not antt_bin.exists():
        raise RuntimeError(f"AnTT binary not found at {antt_bin}")
    if not std_dir.exists():
        raise RuntimeError(f"AnTT stdlib not found at {std_dir}")
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        proj = {
            "name": "karyon_rattle_proofs",
            "src": "src",
            "mounts": {"std": str(std_dir.resolve())},
            "native-extensions": ["nat"],
        }
        (td_p / "antt-project.json").write_text(json.dumps(proj), encoding="utf-8")
        src_dir = td_p / "src"
        src_dir.mkdir()
        for rel_name, content in proof_files.items():
            target = src_dir / rel_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        cache_dir = td_p / "cache"
        env = dict(os.environ, ANTT_CACHE_DIR=str(cache_dir))
        res = subprocess.run(
            [str(antt_bin), "check", "src"],
            cwd=str(td_p),
            env=env,
            capture_output=True,
            text=True,
        )
        dt_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "ok": res.returncode == 0,
            "exit_code": res.returncode,
            "elapsed_ms": dt_ms,
            "stdout": res.stdout.strip(),
            "stderr": res.stderr.strip(),
        }


def compute_merkle(preamble: str, fns: list[RattleFnItem], proof_hashes: dict[str, str]) -> tuple[str, str]:
    ast_merkle = hashlib.sha256(
        json.dumps(
            {
                "preamble_sha256": hashlib.sha256(_norm_ws(preamble).encode("utf-8")).hexdigest(),
                "functions": sorted((f.name, f.hash_hex) for f in fns),
            },
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    proof_merkle = hashlib.sha256(
        json.dumps(sorted(proof_hashes.items()), separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return ast_merkle, proof_merkle


def build_rattle_binary(
    rt_src: str,
    proof_files: dict[str, str],
    out_path: Path,
    module_name: str,
    antt_bin: Path = DEFAULT_ANTT_BIN,
    std_dir: Path = DEFAULT_ANTT_STD,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    # 1. Machine-check all AnTT proofs FIRST — just like Rattle, build fails if proof fails!
    antt_res = run_antt_check(proof_files, antt_bin=antt_bin, std_dir=std_dir)
    if not antt_res["ok"]:
        raise RuntimeError(f"AnTT proof check FAILED (exit {antt_res['exit_code']}):\n{antt_res['stdout']}\n{antt_res['stderr']}")

    preamble, fns = parse_rattle_file(rt_src)
    # 2. Pack .karyon.ast (per-function zstd slices)
    ast_blob = bytearray()
    pre_bytes = preamble.encode("utf-8")
    pre_z = zstd.compress(pre_bytes, level=12)
    ast_blob.extend(pre_z)
    ast_raw_total = len(pre_bytes)

    fn_entries: list[dict[str, Any]] = []
    for f in fns:
        fb = f.source.encode("utf-8")
        fz = zstd.compress(fb, level=12)
        off = len(ast_blob)
        ast_blob.extend(fz)
        ast_raw_total += len(fb)
        fn_entries.append({
            "name": f.name,
            "hash": f.hash_hex,
            "params": f.params,
            "ret": f.ret,
            "total": f.is_total,
            "requires": f.requires,
            "ensures": f.ensures,
            "panics_only_if": f.panics_only_if,
            "ast_offset": off,
            "ast_zstd_len": len(fz),
        })

    # 3. Pack .karyon.proof (per-module zstd slices)
    proof_blob = bytearray()
    proof_entries: list[dict[str, Any]] = []
    proof_hashes: dict[str, str] = {}
    proof_raw_total = 0
    for pname in sorted(proof_files):
        ptxt = proof_files[pname]
        pb = ptxt.encode("utf-8")
        pz = zstd.compress(pb, level=12)
        off = len(proof_blob)
        proof_blob.extend(pz)
        proof_raw_total += len(pb)
        ph = hashlib.sha256(pb).hexdigest()
        proof_hashes[pname] = ph
        proof_entries.append({
            "name": pname,
            "hash": ph,
            "proof_offset": off,
            "proof_zstd_len": len(pz),
        })

    ast_merkle, proof_merkle = compute_merkle(preamble, fns, proof_hashes)

    # 4. Lower contract-stripped Rattle bodies to Rust and compile native ELF64 via rustc -O3
    rust_code = "\n\n".join(([preamble] if preamble else []) + [f.rust_source for f in fns]) + "\n"
    opt_flags = ["-C", "opt-level=3", "-C", "target-cpu=native"]
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        rs_f = td_p / f"{module_name}.rs"
        clean_bin = td_p / "clean_bin"
        rs_f.write_text(rust_code, encoding="utf-8")
        rc = subprocess.run(["rustc", *opt_flags, str(rs_f), "-o", str(clean_bin)], capture_output=True, text=True)
        if rc.returncode != 0:
            raise RuntimeError(f"rustc failed:\n{rc.stderr.strip()}")
        t_rustc = time.perf_counter()

        clean_secs = k.read_elf64_section_list(clean_bin)
        alloc_sha = k.hash_alloc_sections(clean_secs)
        clean_size = clean_bin.stat().st_size

        idx_payload = json.dumps({
            "format": RATTLE_FORMAT_VERSION,
            "language": "rattle+antt",
            "module": module_name,
            "merkle_root": ast_merkle,
            "proof_merkle_root": proof_merkle,
            "preamble_slice": {"ast_offset": 0, "ast_zstd_len": len(pre_z)},
            "order": [f.name for f in fns],
            "functions": fn_entries,
            "proofs": proof_entries,
        }, separators=(",", ":")).encode("utf-8")

        prov_payload = json.dumps({
            "format": RATTLE_FORMAT_VERSION,
            "language": "rattle+antt",
            "module": module_name,
            "merkle_root": ast_merkle,
            "proof_merkle_root": proof_merkle,
            "alloc_sections_sha256": alloc_sha,
            "target_arch": platform.machine(),
            "antt_checked": True,
            "antt_check_ms": antt_res["elapsed_ms"],
            "backend_note": "AnTT proofs machine-checked by anthropics/rattle antt; native codegen via rustc -O3 (MIR->x86_64 refinement requires full 5-stage rattle bootstrap)",
            "ast_embedded": True,
            "ast_raw_bytes": ast_raw_total,
            "ast_zstd_bytes": len(ast_blob),
            "proof_raw_bytes": proof_raw_total,
            "proof_zstd_bytes": len(proof_blob),
            "snapshot_uri": f"karyon+rattle://merkle/{ast_merkle}/{proof_merkle[:16]}",
        }, separators=(",", ":")).encode("utf-8")

        idx_f, ast_f, prf_f, prov_f = td_p / "k.idx", td_p / "k.ast", td_p / "k.proof", td_p / "k.prov"
        idx_f.write_bytes(idx_payload)
        ast_f.write_bytes(bytes(ast_blob))
        prf_f.write_bytes(bytes(proof_blob))
        prov_f.write_bytes(prov_payload)

        obj_cmd = [
            "objcopy",
            "--add-section", f".karyon.prov={prov_f}", "--set-section-flags", ".karyon.prov=contents,readonly",
            "--add-section", f".karyon.idx={idx_f}", "--set-section-flags", ".karyon.idx=contents,readonly",
            "--add-section", f".karyon.ast={ast_f}", "--set-section-flags", ".karyon.ast=contents,readonly",
            "--add-section", f".karyon.proof={prf_f}", "--set-section-flags", ".karyon.proof=contents,readonly",
            str(clean_bin), str(out_path),
        ]
        r2 = subprocess.run(obj_cmd, capture_output=True, text=True)
        if r2.returncode != 0:
            raise RuntimeError(f"objcopy failed: {r2.stderr.strip()}")
        os.chmod(out_path, 0o755)
        t_pack = time.perf_counter()

    return {
        "ok": True,
        "output": str(out_path),
        "module": module_name,
        "merkle_root": ast_merkle,
        "proof_merkle_root": proof_merkle,
        "antt_check_ms": antt_res["elapsed_ms"],
        "sizes": {
            "clean_elf_bytes": clean_size,
            "final_elf_bytes": out_path.stat().st_size,
            "disk_delta_bytes": out_path.stat().st_size - clean_size,
            "idx_bytes": len(idx_payload),
            "ast_zstd_bytes": len(ast_blob),
            "proof_zstd_bytes": len(proof_blob),
            "prov_bytes": len(prov_payload),
            "all_4_sections_bytes": len(idx_payload) + len(ast_blob) + len(proof_blob) + len(prov_payload),
        },
        "timings_ms": {
            "antt_ms": antt_res["elapsed_ms"],
            "rustc_and_total_ms": round((t_pack - t0) * 1000, 2),
        },
    }


def format_agent_index(idx: dict[str, Any]) -> str:
    lines = [f"(idx-rattle {idx['module']} #ast:{idx['merkle_root'][:12]} #proof:{idx['proof_merkle_root'][:12]}"]
    for f in idx["functions"]:
        parts = [f"  (sig {f['name']} ({f['params']}) -> {f['ret']}"]
        if f["total"]:
            parts.append("#[total]")
        for r in f["requires"]:
            parts.append(f"(requires {{{r}}})")
        for e in f["ensures"]:
            parts.append(f"(ensures {{{e}}})")
        for p in f["panics_only_if"]:
            parts.append(f"(panics_only_if {{{p}}})")
        parts.append(f"#{f['hash'][:8]})")
        lines.append(" ".join(parts))
    for pr in idx["proofs"]:
        lines.append(f"  (proof {pr['name']} {pr['proof_zstd_len']}B #{pr['hash'][:8]})")
    lines[-1] += ")"
    return "\n".join(lines)


def unfold_proof_module(bin_path: Path, proof_name: str) -> dict[str, Any]:
    """Unbuffered os.pread + single-frame zstd decompression of a single .antt proof module."""
    with bin_path.open("rb", buffering=0) as f:
        fd = f.fileno()
        hdrs_list, _ = k.read_elf64_headers_and_machine(fd)
        hdrs = {s.name: s for s in hdrs_list}
        idx_h = hdrs[".karyon.idx"]
        prf_h = hdrs[".karyon.proof"]
        idx = json.loads(k._pread_exact(fd, idx_h.sh_offset, idx_h.sh_size).decode("utf-8"))
        matches = [p for p in idx["proofs"] if p["name"] == proof_name or p["hash"].startswith(proof_name.lstrip("#"))]
        if len(matches) != 1:
            raise ValueError(f"Proof module '{proof_name}' not uniquely found")
        entry = matches[0]
        raw = k.decompress_single_zstd_frame(k._pread_exact(fd, prf_h.sh_offset + entry["proof_offset"], entry["proof_zstd_len"]))
        return {
            "name": entry["name"],
            "hash": entry["hash"],
            "zstd_bytes_read": entry["proof_zstd_len"],
            "total_proof_section_bytes": prf_h.sh_size,
            "proof_source": raw.decode("utf-8"),
        }


def verify_rattle_binary(bin_path: Path, recheck_proofs: bool = False) -> dict[str, Any]:
    sec_list, e_machine = k.read_elf64_section_list_with_machine(bin_path)
    secs = {s.name: s for s in sec_list}
    karyon_secs = [s for s in sec_list if s.name.startswith(".karyon.")]
    non_alloc_ok = len(karyon_secs) == len({s.name for s in karyon_secs}) and all((s.sh_flags & k.SHF_ALLOC) == 0 for s in karyon_secs)
    prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
    idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
    ast_bytes = secs[".karyon.ast"].data
    prf_bytes = secs[".karyon.proof"].data

    alloc_ok = k.hash_alloc_sections(sec_list) == prov.get("alloc_sections_sha256")
    arch_ok = k.ELF_MACHINE_NAMES.get(e_machine) == prov.get("target_arch")

    # Verify AST slices
    ast_slices = [("__preamble__", idx["preamble_slice"]["ast_offset"], idx["preamble_slice"]["ast_zstd_len"])] + [
        (f["name"], f["ast_offset"], f["ast_zstd_len"]) for f in idx["functions"]
    ]
    ast_slices.sort(key=lambda x: x[1])
    cov, rsum, parts, ast_ok = 0, 0, {}, True
    for nm, off, zl in ast_slices:
        if off != cov or zl <= 0 or off + zl > len(ast_bytes):
            ast_ok = False
            break
        cov += zl
        raw = k.decompress_single_zstd_frame(ast_bytes[off : off + zl])
        rsum += len(raw)
        parts[nm] = raw.decode("utf-8")
    if cov != len(ast_bytes) or rsum != prov.get("ast_raw_bytes") or len(ast_bytes) != prov.get("ast_zstd_bytes"):
        ast_ok = False

    # Verify Proof slices
    prf_slices = sorted(((p["name"], p["proof_offset"], p["proof_zstd_len"], p["hash"]) for p in idx["proofs"]), key=lambda x: x[1])
    pcov, prsum, pfiles, phashes, prf_ok = 0, 0, {}, {}, True
    for nm, off, zl, eh in prf_slices:
        if off != pcov or zl <= 0 or off + zl > len(prf_bytes):
            prf_ok = False
            break
        pcov += zl
        raw = k.decompress_single_zstd_frame(prf_bytes[off : off + zl])
        prsum += len(raw)
        h = hashlib.sha256(raw).hexdigest()
        if h != eh:
            prf_ok = False
            break
        pfiles[nm] = raw.decode("utf-8")
        phashes[nm] = h
    if pcov != len(prf_bytes) or prsum != prov.get("proof_raw_bytes") or len(prf_bytes) != prov.get("proof_zstd_bytes"):
        prf_ok = False

    reconstructed = "\n\n".join([parts["__preamble__"]] + [parts[n] for n in idx["order"] if parts.get(n)]).strip()
    preamble, fns = parse_rattle_file(reconstructed)
    am, pm = compute_merkle(preamble, fns, phashes)
    merkle_ok = am == prov.get("merkle_root") == idx.get("merkle_root") and pm == prov.get("proof_merkle_root") == idx.get("proof_merkle_root")

    antt_recheck = None
    antt_ok = True
    if recheck_proofs:
        antt_recheck = run_antt_check(pfiles)
        antt_ok = antt_recheck["ok"]

    return {
        "ok": non_alloc_ok and alloc_ok and arch_ok and ast_ok and prf_ok and merkle_ok and antt_ok,
        "format": prov.get("format"),
        "non_alloc_flags_ok": non_alloc_ok,
        "alloc_sections_digest_ok": alloc_ok,
        "target_arch_ok": arch_ok,
        "ast_slices_ok": ast_ok,
        "proof_slices_ok": prf_ok,
        "merkle_verified": merkle_ok,
        "antt_rechecked": antt_recheck,
    }


def patch_rattle_binary(
    bin_path: Path,
    target_fn: str,
    new_fn_rt: str,
    out_path: Path,
    updated_proofs: dict[str, str] | None = None,
) -> dict[str, Any]:
    idx, _ = k.read_index_only(bin_path)
    assert idx is not None
    entry = k.find_fn_entry(idx, target_fn)
    _, new_fns = parse_rattle_file(new_fn_rt)
    if len(new_fns) != 1:
        raise ValueError("Patch must contain exactly one Rattle `fn` item")
    new_fn = new_fns[0]

    secs = k.read_elf64_sections(bin_path)
    ast_bytes = secs[".karyon.ast"].data
    prf_bytes = secs[".karyon.proof"].data

    ps = idx["preamble_slice"]
    preamble = k.decompress_single_zstd_frame(ast_bytes[ps["ast_offset"] : ps["ast_offset"] + ps["ast_zstd_len"]]).decode("utf-8")
    fn_srcs = {
        fi["name"]: k.decompress_single_zstd_frame(ast_bytes[fi["ast_offset"] : fi["ast_offset"] + fi["ast_zstd_len"]]).decode("utf-8")
        for fi in idx["functions"]
    }
    order = list(idx["order"])
    if new_fn.name != entry["name"]:
        order = [new_fn.name if n == entry["name"] else n for n in order]
        fn_srcs.pop(entry["name"], None)
    fn_srcs[new_fn.name] = new_fn.source

    proof_files = {
        pi["name"]: k.decompress_single_zstd_frame(prf_bytes[pi["proof_offset"] : pi["proof_offset"] + pi["proof_zstd_len"]]).decode("utf-8")
        for pi in idx["proofs"]
    }
    if updated_proofs:
        proof_files.update(updated_proofs)

    full_rt = "\n\n".join(([preamble] if preamble else []) + [fn_srcs[n] for n in order]) + "\n"
    return build_rattle_binary(full_rt, proof_files, out_path, module_name=idx["module"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Karyon + Rattle/AnTT proof-and-genome-carrying ELF64 experiment")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pb = sub.add_parser("build")
    pb.add_argument("rt_file")
    pb.add_argument("--proof", action="append", required=True)
    pb.add_argument("-o", "--output", required=True)
    pi = sub.add_parser("inspect")
    pi.add_argument("binary")
    pi.add_argument("--agent", action="store_true")
    pu = sub.add_parser("unfold")
    pu.add_argument("binary")
    pu.add_argument("target")
    pu.add_argument("--proof", action="store_true")
    pv = sub.add_parser("verify")
    pv.add_argument("binary")
    pv.add_argument("--recheck-proofs", action="store_true")
    args = ap.parse_args()
    if args.cmd == "build":
        p = Path(args.rt_file)
        pfiles = {Path(pf).name: Path(pf).read_text(encoding="utf-8") for pf in args.proof}
        print(json.dumps(build_rattle_binary(p.read_text(encoding="utf-8"), pfiles, Path(args.output), p.stem), indent=2))
    elif args.cmd == "inspect":
        idx, prov = k.read_index_only(Path(args.binary))
        assert idx is not None
        print(format_agent_index(idx) if args.agent else json.dumps({"index": idx, "provenance": prov}, indent=2))
    elif args.cmd == "unfold":
        res = unfold_proof_module(Path(args.binary), args.target) if args.proof else k.unfold_single_fn(Path(args.binary), args.target)
        print(json.dumps(res, indent=2))
    elif args.cmd == "verify":
        res = verify_rattle_binary(Path(args.binary), recheck_proofs=args.recheck_proofs)
        print(json.dumps(res, indent=2))
        if not res["ok"]:
            sys.exit(1)
