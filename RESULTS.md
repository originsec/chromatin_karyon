# Karyon Empirical Evaluation Results

All numbers below are taken directly from [`benchmark_results.json`](benchmark_results.json) and [`agent_demo/transcript.md`](agent_demo/transcript.md).

- **Hardware & OS**: AMD Ryzen 9 7900X (12-core, `x86_64`), Linux 7.3.6 (`glibc 2.44`)
- **Toolchains**: `clang 23.1.5`, `rustc 1.97.1`, `Node.js v26.13.1`, `Python 3.14.10`
- **Real BPE Tokenizer**: `llama-tokenize` (`llama.cpp` b12632) using `humanizer-mini-14b-Q4_K_M.gguf` (128K BPE vocabulary)
- **Verified exact printed outputs across all 11 targets per benchmark**: `sieve` = `348513`, `mandelbrot` = `108635`, `matmul` = `3382138.612070`

## 1. Runtime Performance (Median ms, with IQR)

Bold marks the fastest median runtime in each row.

| Benchmark | Py3 in-proc (N=3) | V8 subproc (N=15) | V8 in-proc (N=15) | C `-O0` (N=15) | C `-O3` (N=15) | Rust `-O3` (N=15) | Karyon T0 (N=15) | Karyon T1 packed (N=30) | Karyon T1 clean (N=30) | Karyon T1 no-FMA (N=15) | Karyon T1 ext-link (N=15) | T1 / C `-O3` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `sieve` | 311.521 (4.055) | 35.406 (2.269) | 10.144 (0.323) | 23.832 (1.022) | **6.412** (0.413) | 8.299 (0.425) | 27.926 (1.328) | 6.681 (0.464) | 6.550 (0.507) | 6.624 (0.780) | 6.514 (0.505) | 1.042x |
| `mandelbrot` | 1978.635 (46.707) | 69.139 (3.401) | 43.118 (0.495) | 123.550 (0.979) | 43.259 (0.337) | 44.660 (0.507) | 123.489 (0.644) | **39.935** (0.402) | 39.986 (0.620) | 44.531 (0.628) | 40.321 (0.524) | 0.923x |
| `matmul` | 1488.779 (42.489) | 40.792 (3.976) | 11.708 (0.699) | 19.175 (4.039) | 1.841 (0.220) | 2.141 (0.203) | 20.915 (0.572) | 1.861 (0.118) | **1.821** (0.144) | 1.890 (0.102) | 2.280 (0.153) | 1.011x |

- Empty Node.js startup overhead: median `19.468 ms` (IQR `1.588 ms`, N=15).
- Packed vs. clean ELF runtime delta: `+0.131 ms` (`sieve`), `-0.051 ms` (`mandelbrot`), `+0.040 ms` (`matmul`) — observed median differences fall within the measured run-to-run IQRs (`0.118–0.620 ms`) in these fixed-order batches.
- **Controlled `matmul` linkage ablation:** `karyon_t1_ext_linkage` (`2.280 ms`, `1.238x` C) vs. `karyon_t1_fma_packed` with `internal` linkage (`1.861 ms`, `1.011x` C) directly isolates `internal` linkage as the factor closing the `matmul` gap.
- **Controlled `mandelbrot` FMA ablation:** `karyon_t1_fma_packed` (`39.935 ms`, `0.923x` C) vs. `--no-fma` (`44.531 ms`, `1.029x` C) shows the `0.923x` advantage depends on LLVM FMA contraction.

## 2. Compile & Lazy Inspection Latency (Median ms)

| Benchmark | `clang -O0` (N=5) | `clang -O3` (N=5) | `rustc -O3` (N=5) | Karyon T0 (N=5) | Karyon T1 (N=5) | Karyon T1 frontend (N=5) | `inspect` seek in-proc (N=30) | `unfold` seek in-proc (N=30) | `inspect --agent` CLI subproc (N=10) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `sieve` | **46.809** | 58.725 | 68.004 | 54.920 | 69.030 | 0.760 | 0.042 | 0.045 | 54.254 |
| `mandelbrot` | **45.481** | 51.834 | 61.317 | 55.780 | 63.700 | 0.960 | 0.046 | 0.049 | 56.006 |
| `matmul` | **46.442** | 66.596 | 82.317 | 55.120 | 78.990 | 1.420 | 0.050 | 0.052 | 54.210 |

Note: Karyon build times are measured in-process (`build_binary()` invoking `clang` + `objcopy` subprocesses, excluding Python startup), while C and Rust are external compiler subprocesses. Fresh CLI `python3 karyon.py inspect --agent` takes `54.2–56.0 ms` due to Python startup and module imports; in-process unbuffered `os.pread` index reads take `0.042–0.050 ms`.

## 3. Real 128K BPE Token Counts & ELF Container Footprint

| Benchmark | `inspect --agent` | Karyon fmt (min) | C fmt (min) | Rust fmt (min) | JS fmt (min) | Py3 fmt | Karyon / C Disasm | `.text` B | `.ast` zstd B | All 3 secs B | Karyon disk Δ | C `.src.zst` Δ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `sieve` | **117** | 254 (231) | 235 (218) | 185 (163) | **156** (142) | 158 | 5,567 / 5,004 | 1,527 | 384 | 1,779 | +2,000 B | +400 B |
| `mandelbrot` | **156** | 357 (329) | 322 (301) | 297 (272) | 255 (236) | **236** | 2,471 / 2,805 | 787 | 432 | 1,871 | +2,104 B | +464 B |
| `matmul` | **202** | 499 (456) | 514 (478) | 422 (389) | 387 (358) | **327** | 14,306 / 14,306 | 3,725 | 622 | 2,489 | +2,712 B | +536 B |

- `SPEC.md` full prompt-ready specification: `3,083` chars, **1,018 real BPE tokens**.
- Directive-preserving minified C (`218 / 301 / 478`) verified with `clang -fsyntax-only`.
- Karyon disk overhead vs. plain C `.src.zst` (`zstd -12`): `+1,600 B` (`sieve`), `+1,640 B` (`mandelbrot`), `+2,176 B` (`matmul`).
- GNU `strip --strip-all` preserves `.karyon.idx`, `.karyon.ast`, `.karyon.prov`; `llvm-strip --strip-all` removes all three.

## 4. Exhaustive 132-Mutant Fault-Injection Study

Median static check time across all 132 distinct mutants: **`0.237 ms`** (IQR `0.154 ms`, min `0.127 ms`, max `0.970 ms`). Semantic mutants executed under Tier 0 on reduced inputs (`sieve N=1000`, `mandelbrot 60x60x50`, `matmul 16x16`, `1.5 s` timeout). Note that classes 1–3 violate checker rules by construction, and some semantic mutants access out-of-bounds memory under Karyon's unchecked buffers.

| Fault Class | Distinct Mutants | Caught Statically | Passed Static (Not Exec) | Tier-0 Contract Trap | Timeout / Crash | Silent Wrong / Same Output |
|---|---:|---:|---:|---:|---:|---:|
| Type & explicit cast faults | 52 | 52 (100%) | 0 | — | — | 0 |
| Immutability & undefined identifier faults | 12 | 12 (100%) | 0 | — | — | 0 |
| Effect under-declaration faults (all verified `E_EFFECT`) | 11 | 11 (100%) | 0 | — | — | 0 |
| Silent structural slips (`set`→`let` 0/6, use-site var swap 0/5, effect widen 2/2) | 13 | 2 (15.4%) | 11 | — | — | — |
| Semantic operator faults (executed in Tier 0) | 44 | 0 (0%) | 0 | 2 (4.5%) | 6 | 30 wrong, 6 same output |
| **Total** | **132** | **77 (58.3%)** | **11** | **2** | **6** | **36** |

## 5. Live Claude Code Feasibility Demo

- **Agent**: Claude Code (`claude-opus-5-6`, `--effort medium`) in an isolated directory containing only `metrics_bin`, `karyon.py`, and `SPEC.md` (zero `.krn` source files; ran against the earlier 2,390-byte `SPEC.md` and 1,963-line format-`2.0` `karyon.py` snapshot preserved in `agent_demo/transcript.md`—all three historical binaries pass `karyon verify` via legacy format-`2.0` support).
- **Task 1 (Zero-source binary rebuild)**: Verified `metrics_bin` (`110`), inspected via `inspect --agent`, lazily unfolded only `score_item` (`360017ce`, reading 74 of 321 compressed bytes in `.karyon.ast`), created `score_item.patch.krn` changing `(* x 2)` to `(* x x)`, rebuilt and verified `metrics_v2` (`385`), and afterwards ran `view ./metrics_v2` to review all four projected functions.
- **Task 2 (Synthesis in-session)**: Read `SPEC.md` (plus `karyon.py` CLI help/excerpts during Task 1), wrote `coprime.krn`, compiled `coprime_bin` in `51.64 ms` (build-only) with zero Karyon compiler/type/effect errors, verified `"ok": true`, and printed `24463` (matching Python `math.gcd`). The 6 core Bash invocations included 2 CLI/shell retries (`compile --help` invalid subcommand and a zsh alias collision on `r()`).
