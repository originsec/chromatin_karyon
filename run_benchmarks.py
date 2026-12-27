#!/usr/bin/env python3
"""
Rigorous Empirical Benchmark & Exhaustive Fault-Injection Suite for Karyon.

Produces /home/depmod/research/ai-native-pl/benchmark_results.json with:
  1. Hardware/toolchain metadata (CPU model, compiler versions).
  2. Runtime benchmarks (N=15 runs, median + IQR + min/max):
     - Python 3, Node.js V8 (in-process kernel timing separating Node startup!),
       C (clang -O0 and -O3), Rust (rustc -O3), Karyon Tier 0 (-O0),
       Karyon Tier 1 (-O3 with FMA contract ON and --no-fma OFF to diagnose matmul!),
       and Clean ELF vs. Packed ELF (N=30 runs) to empirically test section overhead.
  3. Compile & CLI inspection latency (N=5 runs, median + IQR):
     - clang -O0, clang -O3, rustc -O3, Karyon Tier 0, Karyon Tier 1,
       plus measured frontend check time, `read_index_only`, and `unfold_single_fn`.
  4. Container size comparison:
     - Karyon sections (.karyon.idx, .karyon.ast, .karyon.prov) vs. C source zstd tarball via objcopy,
       plus empirical GNU `strip --strip-all` vs. `llvm-strip --strip-all` survival checks.
  5. Exhaustive Fault-Injection Study (no sampling with replacement!):
     - Enumerates every distinct mutant across 5 classes, INCLUDING realistic silent slips
       (set->let shadowing, in-scope same-type variable swaps, effect over-declaration),
       AND compiles+executes semantic operator mutants under Tier 0 contracts (1.5s timeout).
  6. Raw text strings exported for exact real-BPE tokenization by tokenize_bench.py.
"""

from __future__ import annotations

import json
import os
import platform
import re
import statistics
import subprocess
import tempfile
import time
from compression import zstd
from pathlib import Path
from typing import Any

import karyon as k

ROOT = Path(__file__).parent
BENCH_DIR = ROOT / "bench"
OUT_JSON = ROOT / "benchmark_results.json"
TOKEN_INPUTS_JSON = ROOT / "token_inputs.json"


def summarize(samples: list[float]) -> dict[str, float]:
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    return {
        "n": n,
        "median_ms": round(med, 3),
        "iqr_ms": round(q3 - q1, 3),
        "min_ms": round(s[0], 3),
        "max_ms": round(s[-1], 3),
    }


def time_cmd(cmd: list[str], runs: int = 15, warmup: int = 2) -> tuple[dict[str, float], str]:
    out = ""
    for _ in range(warmup):
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
    times: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        times.append((time.perf_counter() - t0) * 1000.0)
        out = proc.stdout.strip()
    return summarize(times), out


def time_node_in_process(js_path: Path, runs: int = 15, warmup: int = 3) -> tuple[dict[str, float], str]:
    """Measure V8 kernel execution inside Node.js (excluding Node process startup)."""
    src = js_path.read_text(encoding="utf-8")
    # Extract the final console.log(<call>) expression so we can time it in-process
    m = re.search(r"console\.log\((.*)\);\s*$", src)
    assert m, f"Could not find console.log in {js_path}"
    expr = m.group(1)
    body = src[: m.start()]
    harness = f"""
{body}
let lastOut = "";
for (let w = 0; w < {warmup}; w++) {{ lastOut = String({expr}); }}
const times = [];
for (let i = 0; i < {runs}; i++) {{
  const t0 = performance.now();
  lastOut = String({expr});
  times.push(performance.now() - t0);
}}
console.log(JSON.stringify({{ out: lastOut, times }}));
"""
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout.strip())
    return summarize(data["times"]), data["out"]


def time_python_in_process(py_path: Path, runs: int = 3) -> tuple[dict[str, float], str]:
    src = py_path.read_text(encoding="utf-8")
    m = re.search(r'if __name__ == "__main__":\s*\n\s*print\((.*)\)\s*$', src)
    assert m, f"Could not parse main print in {py_path}"
    expr = m.group(1)
    body = src[: m.start()]
    harness = f"""
import json, time
{body}
times = []
out = ""
for _ in range({runs}):
    t0 = time.perf_counter()
    out = str({expr})
    times.append((time.perf_counter() - t0) * 1000.0)
print(json.dumps({{"out": out, "times": times}}))
"""
    proc = subprocess.run(["python3", "-c", harness], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout.strip())
    return summarize(data["times"]), data["out"]


def minify_generic(src: str, preserve_directives: bool = False) -> str:
    """Whitespace-minify any source file cleanly for symmetric minified-vs-minified token comparison."""
    directives: list[str] = []
    code_lines: list[str] = []
    for raw_ln in src.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("//") or ln.startswith(";"):
            continue
        if preserve_directives and ln.startswith("#"):
            directives.append(ln)
        else:
            code_lines.append(ln)
    body = re.sub(r"\s+", " ", " ".join(code_lines)).strip()
    return ("\n".join(directives) + "\n" + body) if directives else body


def disassemble_user_functions(bin_path: Path, symbol_prefixes: list[str]) -> str:
    proc = subprocess.run(["objdump", "-d", "--no-show-raw-insn", str(bin_path)], capture_output=True, text=True, check=True)
    lines = proc.stdout.splitlines()
    kept: list[str] = []
    capture = False
    for line in lines:
        if line.startswith("Disassembly of section "):
            capture = False
            continue
        if line.endswith(">:") and "<" in line:
            sym = line.split("<", 1)[1].split(">", 1)[0]
            capture = any(sym.startswith(p) for p in symbol_prefixes)
        if capture:
            kept.append(line)
    return "\n".join(kept)


def get_cpu_model() -> str:
    try:
        for ln in Path("/proc/cpuinfo").read_text().splitlines():
            if ln.startswith("model name"):
                return ln.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def run_single_benchmark(name: str, td: Path, token_corpus: dict[str, str]) -> dict[str, Any]:
    krn_path = BENCH_DIR / f"{name}.krn"
    c_path = BENCH_DIR / f"{name}.c"
    rs_path = BENCH_DIR / f"{name}.rs"
    js_path = BENCH_DIR / f"{name}.js"
    py_path = BENCH_DIR / f"{name}.py"

    krn_src = krn_path.read_text(encoding="utf-8")
    mod = k.parse_module(krn_src)
    k.check_module(mod)
    k.compute_content_hashes(mod)
    krn_canon = mod.canonical_source()

    c_o0_bin = td / f"{name}_c_o0"
    c_o3_bin = td / f"{name}_c_o3"
    rs_bin = td / f"{name}_rs"
    krn_t0_bin = td / f"{name}_krn_t0"
    krn_t1_fma_bin = td / f"{name}_krn_t1_fma"
    krn_t1_nofma_bin = td / f"{name}_krn_t1_nofma"
    krn_t1_ext_bin = td / f"{name}_krn_t1_ext"
    krn_t1_clean_bin = td / f"{name}_krn_t1_clean"

    # 1. Compile timings (N=5 builds, 1 warmup)
    c_o0_comp, _ = time_cmd(["clang", "-O0", str(c_path), "-o", str(c_o0_bin)], runs=5, warmup=1)
    c_o3_comp, _ = time_cmd(["clang", "-O3", "-march=native", str(c_path), "-o", str(c_o3_bin)], runs=5, warmup=1)
    rs_comp, _ = time_cmd(["rustc", "-C", "opt-level=3", "-C", "target-cpu=native", str(rs_path), "-o", str(rs_bin)], runs=5, warmup=1)

    t0_totals, t0_front = [], []
    for _ in range(5):
        inf = k.build_binary(krn_src, krn_t0_bin, tier="fast")
        t0_totals.append(inf["timings_ms"]["total"])
        t0_front.append(inf["timings_ms"]["parse_check_hash"] + inf["timings_ms"]["ir_emit"])

    t1_totals, t1_front = [], []
    rel_info = None
    for _ in range(5):
        rel_info = k.build_binary(krn_src, krn_t1_fma_bin, tier="release", fma_contract=True, internal_linkage=True)
        t1_totals.append(rel_info["timings_ms"]["total"])
        t1_front.append(rel_info["timings_ms"]["parse_check_hash"] + rel_info["timings_ms"]["ir_emit"])

    k.build_binary(krn_src, krn_t1_nofma_bin, tier="release", fma_contract=False, internal_linkage=True)
    k.build_binary(krn_src, krn_t1_ext_bin, tier="release", fma_contract=True, internal_linkage=False)

    # Create a clean copy with NO .karyon.* sections for empirical section-overhead runtime test!
    subprocess.run(
        ["objcopy", "--remove-section=.karyon.idx", "--remove-section=.karyon.ast", "--remove-section=.karyon.prov",
         str(krn_t1_fma_bin), str(krn_t1_clean_bin)],
        check=True, capture_output=True,
    )
    os.chmod(krn_t1_clean_bin, 0o755)

    # Measure in-process seek inspect/unfold (N=30) AND fresh CLI subprocess inspect --agent (N=10)
    ins_times, unf_times = [], []
    target_fn = mod.fns[0].name
    for _ in range(30):
        t_a = time.perf_counter()
        k.read_index_only(krn_t1_fma_bin)
        ins_times.append((time.perf_counter() - t_a) * 1000.0)
        t_b = time.perf_counter()
        k.unfold_single_fn(krn_t1_fma_bin, target_fn)
        unf_times.append((time.perf_counter() - t_b) * 1000.0)
    ins_cli_run, ins_agent_out = time_cmd(
        ["python3", str(ROOT / "karyon.py"), "inspect", "--agent", str(krn_t1_fma_bin)], runs=10, warmup=1
    )

    # 2. Runtime timings (N=15 runs, plus N=30 clean vs packed!)
    c_o0_run, c_o0_out = time_cmd([str(c_o0_bin)], runs=15, warmup=2)
    c_o3_run, c_o3_out = time_cmd([str(c_o3_bin)], runs=15, warmup=2)
    rs_run, rs_out = time_cmd([str(rs_bin)], runs=15, warmup=2)
    krn_t0_run, krn_t0_out = time_cmd([str(krn_t0_bin)], runs=15, warmup=2)
    krn_t1_fma_run, krn_t1_fma_out = time_cmd([str(krn_t1_fma_bin)], runs=30, warmup=3)
    krn_t1_clean_run, krn_t1_clean_out = time_cmd([str(krn_t1_clean_bin)], runs=30, warmup=3)
    krn_t1_nofma_run, krn_t1_nofma_out = time_cmd([str(krn_t1_nofma_bin)], runs=15, warmup=2)
    krn_t1_ext_run, krn_t1_ext_out = time_cmd([str(krn_t1_ext_bin)], runs=15, warmup=2)
    v8_sub_run, v8_sub_out = time_cmd(["node", str(js_path)], runs=15, warmup=2)
    v8_inproc_run, v8_inproc_out = time_node_in_process(js_path, runs=15, warmup=3)
    py_inproc_run, py_inproc_out = time_python_in_process(py_path, runs=3)

    # Verify exact printed output consistency across EVERY target
    outputs = {
        "c_o0": c_o0_out, "c_o3": c_o3_out, "rust_o3": rs_out,
        "karyon_t0": krn_t0_out, "karyon_t1_fma": krn_t1_fma_out, "karyon_t1_clean": krn_t1_clean_out,
        "karyon_t1_nofma": krn_t1_nofma_out, "karyon_t1_ext": krn_t1_ext_out,
        "v8_sub": v8_sub_out, "v8_inproc": v8_inproc_out, "python3": py_inproc_out,
    }
    assert len(set(outputs.values())) == 1, f"Exact printed output mismatch on {name}: {outputs}"

    # 3. Container comparison: Karyon sections vs. objcopy-embedded zstd C source baseline
    c_src_raw = c_path.read_bytes()
    c_src_zstd = zstd.compress(c_src_raw, level=12)
    c_with_src = td / f"{name}_c_embedded"
    c_zstd_file = td / f"{name}_c.zst"
    c_zstd_file.write_bytes(c_src_zstd)
    subprocess.run(
        ["objcopy", "--add-section", f".src.zst={c_zstd_file}", "--set-section-flags", ".src.zst=contents,readonly",
         str(c_o3_bin), str(c_with_src)],
        check=True, capture_output=True,
    )

    # Check GNU strip vs llvm-strip survival
    gnu_s = td / f"{name}_gnu_strip"
    llvm_s = td / f"{name}_llvm_strip"
    gnu_s.write_bytes(krn_t1_fma_bin.read_bytes())
    llvm_s.write_bytes(krn_t1_fma_bin.read_bytes())
    subprocess.run(["strip", "--strip-all", str(gnu_s)], check=True, capture_output=True)
    subprocess.run(["llvm-strip", "--strip-all", str(llvm_s)], check=True, capture_output=True)
    gnu_kept = sorted(s for s in k.read_elf64_sections(gnu_s) if s.startswith(".karyon."))
    llvm_kept = sorted(s for s in k.read_elf64_sections(llvm_s) if s.startswith(".karyon."))

    # 4. Collect texts for real BPE tokenization (both formatted and minified!)
    idx, prov = k.read_index_only(krn_t1_fma_bin)
    inspect_compact = json.dumps({"chromatin_index": idx, "provenance": prov}, separators=(",", ":"))
    inspect_idx_only = json.dumps(idx["functions"], separators=(",", ":"))
    disasm_krn = disassemble_user_functions(krn_t1_fma_bin, ["krn_", "main"])
    disasm_c = disassemble_user_functions(c_o3_bin, ["main", "mark_composites", "count_primes", "in_set", "count_pixels", "fill_a", "fill_b", "mul_sum", "run_matmul"])

    c_txt = c_path.read_text(encoding="utf-8")
    rs_txt = rs_path.read_text(encoding="utf-8")
    js_txt = js_path.read_text(encoding="utf-8")
    py_txt = py_path.read_text(encoding="utf-8")

    # Verify minified C still compiles cleanly!
    c_min_txt = minify_generic(c_txt, preserve_directives=True)
    c_min_f = td / f"{name}_min.c"
    c_min_f.write_text(c_min_txt, encoding="utf-8")
    subprocess.run(["clang", "-fsyntax-only", str(c_min_f)], check=True, capture_output=True)

    token_corpus[f"{name}:karyon_formatted"] = krn_src
    token_corpus[f"{name}:karyon_minified"] = krn_canon
    token_corpus[f"{name}:karyon_inspect_agent"] = ins_agent_out
    token_corpus[f"{name}:karyon_idx_fns_compact"] = inspect_idx_only
    token_corpus[f"{name}:karyon_inspect_cli_compact"] = inspect_compact
    token_corpus[f"{name}:c_formatted"] = c_txt
    token_corpus[f"{name}:c_minified"] = c_min_txt
    token_corpus[f"{name}:rust_formatted"] = rs_txt
    token_corpus[f"{name}:rust_minified"] = minify_generic(rs_txt)
    token_corpus[f"{name}:js_formatted"] = js_txt
    token_corpus[f"{name}:js_minified"] = minify_generic(js_txt)
    token_corpus[f"{name}:python_formatted"] = py_txt
    token_corpus[f"{name}:disasm_karyon_o3"] = disasm_krn
    token_corpus[f"{name}:disasm_c_o3"] = disasm_c

    ver = k.verify_binary(krn_t1_fma_bin)
    assert ver["ok"] is True

    return {
        "name": name,
        "verified_output": krn_t1_fma_out,
        "compile_ms": {
            "clang_o0": c_o0_comp,
            "clang_o3": c_o3_comp,
            "rustc_o3": rs_comp,
            "karyon_t0": summarize(t0_totals),
            "karyon_t0_frontend": summarize(t0_front),
            "karyon_t1": summarize(t1_totals),
            "karyon_t1_frontend": summarize(t1_front),
            "inspect_read_ms": summarize(ins_times),
            "unfold_single_fn_ms": summarize(unf_times),
            "inspect_cli_subprocess_ms": ins_cli_run,
        },
        "runtime_ms": {
            "python3_inproc": py_inproc_run,
            "node_v8_subprocess": v8_sub_run,
            "node_v8_inproc": v8_inproc_run,
            "clang_o0": c_o0_run,
            "clang_o3": c_o3_run,
            "rustc_o3": rs_run,
            "karyon_t0": krn_t0_run,
            "karyon_t1_fma_packed": krn_t1_fma_run,
            "karyon_t1_fma_clean": krn_t1_clean_run,
            "karyon_t1_nofma": krn_t1_nofma_run,
            "karyon_t1_ext_linkage": krn_t1_ext_run,
        },
        "ratios": {
            "karyon_t1_vs_clang_o3": round(krn_t1_fma_run["median_ms"] / c_o3_run["median_ms"], 3),
            "karyon_t1_nofma_vs_clang_o3": round(krn_t1_nofma_run["median_ms"] / c_o3_run["median_ms"], 3),
            "karyon_t1_ext_vs_clang_o3": round(krn_t1_ext_run["median_ms"] / c_o3_run["median_ms"], 3),
            "packed_vs_clean_delta_ms": round(krn_t1_fma_run["median_ms"] - krn_t1_clean_run["median_ms"], 3),
            "python_vs_karyon_t1_speedup": round(py_inproc_run["median_ms"] / krn_t1_fma_run["median_ms"], 1),
            "v8_inproc_vs_karyon_t1_speedup": round(v8_inproc_run["median_ms"] / krn_t1_fma_run["median_ms"], 2),
        },
        "elf_container": {
            "clean_elf_bytes": rel_info["sizes"]["clean_elf_bytes"],
            "final_elf_bytes": rel_info["sizes"]["final_elf_bytes"],
            "disk_delta_bytes": rel_info["sizes"]["final_elf_bytes"] - rel_info["sizes"]["clean_elf_bytes"],
            "text_bytes": ver["text_bytes"],
            "ast_raw_bytes": rel_info["sizes"]["ast_raw_bytes"],
            "ast_zstd_bytes": rel_info["sizes"]["ast_zstd_bytes"],
            "idx_bytes": rel_info["sizes"]["idx_bytes"],
            "prov_bytes": rel_info["sizes"]["prov_bytes"],
            "all_karyon_sections_bytes": rel_info["sizes"]["ast_zstd_bytes"] + rel_info["sizes"]["idx_bytes"] + rel_info["sizes"]["prov_bytes"],
            "c_baseline_src_zstd_bytes": len(c_src_zstd),
            "c_baseline_disk_delta_bytes": c_with_src.stat().st_size - c_o3_bin.stat().st_size,
            "gnu_strip_all_keeps": gnu_kept,
            "llvm_strip_all_keeps": llvm_kept,
            "verify_ok": ver["ok"],
        },
    }


def run_exhaustive_fault_injection(td: Path) -> dict[str, Any]:
    """
    Exhaustive single-site fault injection (NO sampling with replacement).
    Tests BOTH rule-violating edits AND realistic silent structural slips,
    AND actually builds & executes semantic operator mutants in Tier 0 (fast)
    against our pre/post contracts!
    """
    programs = {name: (BENCH_DIR / f"{name}.krn").read_text(encoding="utf-8") for name in ("sieve", "mandelbrot", "matmul")}
    # Use smaller problem sizes when executing semantic mutants so every mutant runs in <10ms
    exec_scale = {
        "sieve": ("5000000", "1000"),
        "mandelbrot": ("(count_pixels 800 200)", "(count_pixels 60 50)"),
        "matmul": ("(run_matmul 240)", "(run_matmul 16)"),
    }
    golden_small: dict[str, str] = {}
    for name, src in programs.items():
        old_s, new_s = exec_scale[name]
        small_src = src.replace(old_s, new_s)
        bp = td / f"golden_{name}"
        k.build_binary(small_src, bp, tier="fast")
        golden_small[name] = subprocess.run([str(bp)], capture_output=True, text=True, check=True).stdout.strip()

    check_times_ms: list[float] = []

    def static_check(src: str) -> tuple[bool, list[str]]:
        t0 = time.perf_counter()
        try:
            m = k.parse_module(src)
            k.check_module(m)
            check_times_ms.append((time.perf_counter() - t0) * 1000.0)
            return True, []
        except k.KaryonError as exc:
            check_times_ms.append((time.perf_counter() - t0) * 1000.0)
            return False, [d.code for d in exc.diagnostics]

    classes: dict[str, dict[str, Any]] = {}

    # 1. Type / explicit cast faults (all unique sites)
    c1_muts = []
    for name, src in programs.items():
        for m in re.finditer(r"(?<=\s)(?:0\.0|1\.0|4\.0|2|0|1)(?=[\s)])", src):
            rep = "1.0" if "." not in m.group(0) else "1"
            c1_muts.append(src[: m.start()] + rep + src[m.end() :])
        for m in re.finditer(r"\((?:i2f|i2u8)\s+([^()]+)\)", src):
            c1_muts.append(src[: m.start()] + m.group(1) + src[m.end() :])
    c1_unique = list(dict.fromkeys(c1_muts))
    c1_caught = sum(1 for s in c1_unique if not static_check(s)[0])
    classes["type_and_cast_faults"] = {"distinct_mutants": len(c1_unique), "caught_static": c1_caught, "passed_static": len(c1_unique) - c1_caught}

    # 2. Immutability / undefined-identifier faults (all unique sites)
    c2_muts = []
    for name, src in programs.items():
        for m in re.finditer(r"\(mut ", src):
            c2_muts.append(src[: m.start()] + "(let " + src[m.end() :])
        for m in re.finditer(r"\(set (\w+)", src):
            c2_muts.append(src[: m.start(1)] + m.group(1) + "_typo" + src[m.end(1) :])
    c2_unique = list(dict.fromkeys(c2_muts))
    c2_caught = sum(1 for s in c2_unique if not static_check(s)[0])
    classes["immutability_and_undef_faults"] = {"distinct_mutants": len(c2_unique), "caught_static": c2_caught, "passed_static": len(c2_unique) - c2_caught}

    # 3. Effect under-declaration faults (all unique sites; inject print AFTER all pre/post contracts!)
    c3_muts = []
    for name, src in programs.items():
        for m in re.finditer(r"\((?:write|alloc|io|alloc write|alloc io|alloc io write)\)", src):
            c3_muts.append(src[: m.start()] + "()" + src[m.end() :])
        for m in re.finditer(r"\(\)\n(?:\s+\((?:pre|post)[^\n]+\)\n)*", src):
            c3_muts.append(src[: m.end()] + "    (print_i64 1)\n" + src[m.end() :])
    c3_unique = list(dict.fromkeys(c3_muts))
    c3_results = [static_check(s) for s in c3_unique]
    assert all((not ok) and ("E_EFFECT" in codes) for ok, codes in c3_results), f"Non-E_EFFECT in class 3: {c3_results}"
    c3_caught = sum(1 for ok, _ in c3_results if not ok)
    classes["effect_underdeclaration_faults"] = {"distinct_mutants": len(c3_unique), "caught_static": c3_caught, "passed_static": len(c3_unique) - c3_caught}

    # 4. Realistic silent structural slips — broken down cleanly by sub-class!
    c4_set_to_let = []
    c4_effect_widen = []
    for name, src in programs.items():
        for m in re.finditer(r"\(set ", src):
            c4_set_to_let.append(src[: m.start()] + "(let " + src[m.end() :])
        for m in re.finditer(r" (?:i64|f64|void) \(\)", src):
            c4_effect_widen.append(src[: m.end() - 2] + "(alloc io write)" + src[m.end() :])
    # Swap zr->zi and cr->ci ONLY at variable use sites (never inside `(let cr ...)` declarations)
    msrc = programs["mandelbrot"]
    c4_var_swap = []
    for a, b in (("zr", "zi"), ("cr", "ci")):
        for m in re.finditer(rf"(?<=[(\s]){a}(?=[\s)])", msrc):
            if m.start() > msrc.find("(for "):
                # Skip binding name immediately after `(let ` or `(mut ` or `(set `
                prefix = msrc[max(0, m.start() - 6) : m.start()]
                if prefix.endswith("(let ") or prefix.endswith("(mut ") or prefix.endswith("(set "):
                    continue
                c4_var_swap.append(msrc[: m.start()] + b + msrc[m.end() :])

    c4_set_u = list(dict.fromkeys(c4_set_to_let))
    c4_wid_u = list(dict.fromkeys(c4_effect_widen))
    c4_swp_u = list(dict.fromkeys(c4_var_swap))
    c4_set_c = sum(1 for s in c4_set_u if not static_check(s)[0])
    c4_wid_c = sum(1 for s in c4_wid_u if not static_check(s)[0])
    c4_swp_c = sum(1 for s in c4_swp_u if not static_check(s)[0])
    c4_total = len(c4_set_u) + len(c4_wid_u) + len(c4_swp_u)
    c4_caught = c4_set_c + c4_wid_c + c4_swp_c
    classes["silent_structural_slips_shadow_swap_widen"] = {
        "distinct_mutants": c4_total,
        "caught_static": c4_caught,
        "passed_static": c4_total - c4_caught,
        "subclasses": {
            "set_to_let_shadowing": {"distinct": len(c4_set_u), "caught_static": c4_set_c},
            "in_scope_var_swap_use_sites": {"distinct": len(c4_swp_u), "caught_static": c4_swp_c},
            "effect_widening": {"distinct": len(c4_wid_u), "caught_static": c4_wid_c},
        },
    }

    # 5. Well-typed semantic operator faults — exhaustively enumerated AND executed under Tier-0 contracts!
    op_swaps = {"+": "-", "-": "+", "<": "<=", "<=": "<", ">": ">=", ">=": ">", "*": "+"}
    c5_items: list[tuple[str, str]] = []
    for name, src in programs.items():
        seen_src = set()
        for m in re.finditer(r"\(([+\-*]|<=|>=|<|>)\s", src):
            # Only mutate inside function bodies (skip pre/post headers so contracts remain the oracle)
            line_start = src.rfind("\n", 0, m.start()) + 1
            line = src[line_start : src.find("\n", m.start())]
            if "(pre " in line or "(post " in line:
                continue
            mut = src[: m.start(1)] + op_swaps[m.group(1)] + src[m.end(1) :]
            if mut not in seen_src:
                seen_src.add(mut)
                c5_items.append((name, mut))

    c5_caught_static = 0
    c5_contract_trap = 0
    c5_timeout_or_crash = 0
    c5_wrong_output = 0
    c5_same_output = 0
    for idx_m, (name, mut_src) in enumerate(c5_items):
        ok, _ = static_check(mut_src)
        if not ok:
            c5_caught_static += 1
            continue
        old_s, new_s = exec_scale[name]
        small_mut = mut_src.replace(old_s, new_s)
        bp = td / f"sem_{name}_{idx_m}"
        k.build_binary(small_mut, bp, tier="fast")
        try:
            proc = subprocess.run([str(bp)], capture_output=True, text=True, timeout=1.5)
            if proc.returncode == 101:
                c5_contract_trap += 1
            elif proc.returncode != 0:
                c5_timeout_or_crash += 1
            elif proc.stdout.strip() != golden_small[name]:
                c5_wrong_output += 1
            else:
                c5_same_output += 1
        except subprocess.TimeoutExpired:
            c5_timeout_or_crash += 1

    classes["semantic_operator_faults_executed_tier0"] = {
        "distinct_mutants": len(c5_items),
        "caught_static": c5_caught_static,
        "caught_tier0_contract_trap": c5_contract_trap,
        "timeout_or_crash": c5_timeout_or_crash,
        "silent_wrong_output": c5_wrong_output,
        "same_printed_output": c5_same_output,
        "reduced_exec_inputs": {"sieve": "N=1000", "mandelbrot": "60x60x50", "matmul": "16x16", "timeout_s": 1.5},
    }

    total_mutants = sum(c["distinct_mutants"] for c in classes.values())
    total_static = sum(c["caught_static"] for c in classes.values())
    return {
        "total_distinct_mutants": total_mutants,
        "total_caught_static": total_static,
        "overall_static_catch_pct": round(100.0 * total_static / total_mutants, 1),
        "static_check_time_ms": summarize(check_times_ms),
        "classes": classes,
    }


def main() -> None:
    node_start, _ = time_cmd(["node", "-e", ""], runs=15, warmup=2)
    token_corpus: dict[str, str] = {
        "spec_md": (ROOT / "SPEC.md").read_text(encoding="utf-8"),
    }

    results: dict[str, Any] = {
        "environment": {
            "cpu": get_cpu_model(),
            "arch": platform.machine(),
            "os": platform.platform(),
            "clang": k.get_clang_version(),
            "rustc": subprocess.run(["rustc", "--version"], capture_output=True, text=True).stdout.strip(),
            "node": subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip(),
            "python": platform.python_version(),
            "node_empty_startup_ms": node_start,
        },
        "benchmarks": [],
        "fault_injection": {},
    }

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        for name in ("sieve", "mandelbrot", "matmul"):
            print(f"Benchmarking {name} (N=15/30) ...", flush=True)
            res = run_single_benchmark(name, td_p, token_corpus)
            results["benchmarks"].append(res)
            r = res["runtime_ms"]
            print(
                f"  out={res['verified_output']} | "
                f"c-O3={r['clang_o3']['median_ms']}ms, rust={r['rustc_o3']['median_ms']}ms, "
                f"krn-T1(fma)={r['karyon_t1_fma_packed']['median_ms']}ms (clean={r['karyon_t1_fma_clean']['median_ms']}ms), "
                f"krn-T1(nofma)={r['karyon_t1_nofma']['median_ms']}ms, "
                f"v8-inproc={r['node_v8_inproc']['median_ms']}ms (sub={r['node_v8_subprocess']['median_ms']}ms), "
                f"py={r['python3_inproc']['median_ms']}ms"
            )
            print(
                f"  compile: c-O0={res['compile_ms']['clang_o0']['median_ms']}ms, krn-T0={res['compile_ms']['karyon_t0']['median_ms']}ms, "
                f"c-O3={res['compile_ms']['clang_o3']['median_ms']}ms, krn-T1={res['compile_ms']['karyon_t1']['median_ms']}ms, "
                f"inspect={res['compile_ms']['inspect_read_ms']['median_ms']}ms, unfold={res['compile_ms']['unfold_single_fn_ms']['median_ms']}ms"
            )
            e = res["elf_container"]
            print(
                f"  ELF: .text={e['text_bytes']}B, .ast={e['ast_zstd_bytes']}B, .idx={e['idx_bytes']}B, .prov={e['prov_bytes']}B "
                f"(disk +{e['disk_delta_bytes']}B vs C-src-zstd +{e['c_baseline_disk_delta_bytes']}B)"
            )

        print("\nRunning exhaustive fault-injection study (with Tier-0 execution of semantic mutants) ...", flush=True)
        fi = run_exhaustive_fault_injection(td_p)
        results["fault_injection"] = fi
        print(json.dumps(fi, indent=2))

    OUT_JSON.write_text(json.dumps(results, indent=2), encoding="utf-8")
    TOKEN_INPUTS_JSON.write_text(json.dumps(token_corpus, indent=2), encoding="utf-8")
    print(f"\nSaved {OUT_JSON} and {TOKEN_INPUTS_JSON}")


if __name__ == "__main__":
    main()
