# Karyon — Canonical Systems Language & Self-Carrying ELF64 Binary Container

**Karyon** (Greek: *nucleus*) is an experimental canonical S-expression systems language, two-tier LLVM AOT compiler, and self-carrying Linux ELF64 binary container designed around autonomous AI agents inspecting, verifying, and rebuilding native executables without an external source repository.

> **Explicit Safety Note:** Karyon is a research prototype and is **not memory-safe** (buffer `get`/`put` operations perform no bounds checks, `free` does not guard against use-after-free/double-free, and signed division/remainder by zero or `INT64_MIN / -1` inherit LLVM UB). See [`DESIGN.md`](DESIGN.md) and [`SPEC.md`](SPEC.md) for exact semantics and limitations.

## Quick Start

Requirements: Python 3.14+ (stdlib `compression.zstd`), `clang`, GNU `objcopy` (`binutils`), Linux `x86_64`.

```bash
# Run all 10 compiler soundness & verifier regression tests
python3 test_karyon.py

# Build a self-carrying native ELF64 executable
python3 karyon.py build bench/sieve.krn -o sieve_bin --tier release
./sieve_bin                                # 348513

# Verify SHF_ALLOC section digest, non-ALLOC flags, per-slice AST & Merkle root
python3 karyon.py verify sieve_bin

# Chromatin-folded agent view (seeks directly to .karyon.idx + .karyon.prov)
python3 karyon.py inspect --agent sieve_bin

# Lazily seek & decompress a single function slice from .karyon.ast
python3 karyon.py unfold sieve_bin count_primes

# Deterministic human-readable pseudocode view from the binary alone
python3 karyon.py view sieve_bin --fn count_primes
```

## Repository Contents

- [`karyon.py`](karyon.py) — Parser, static type/effect/contract checker, 256-bit alpha-normalized + Tarjan SCC content hasher, two-tier LLVM IR compiler, seekable ELF64 container CLI (`check`, `build`, `inspect`, `unfold`, `view`, `patch`, `verify`).
- [`SPEC.md`](SPEC.md) — Complete prompt-ready Karyon language specification (`1,274` real BPE tokens, including `ksc.py` systems extensions).
- [`CONTAINER_SPEC.md`](CONTAINER_SPEC.md) — Format-agnostic self-carrying chromatin container wire specification (`2,631` real BPE tokens, including Format `2.2-sys` binary `KIDX` v2 and call-graph scoping).
- [`DESIGN.md`](DESIGN.md) — Architecture, ELF64 section layout, integrity model, and limitations.
- [`test_karyon.py`](test_karyon.py) — 10 soundness, hashing, codegen, and tamper-detection regression tests.
- [`bench/`](bench/) — `sieve`, `mandelbrot`, and `matmul` implementations across Karyon, C, Rust, JavaScript (V8), and Python.
- [`run_benchmarks.py`](run_benchmarks.py) & [`tokenize_bench.py`](tokenize_bench.py) — Reproducible runtime, compile, container-size, real 128K BPE token, and exhaustive 132-mutant fault-injection suite (`benchmark_results.json`, [`RESULTS.md`](RESULTS.md)).
- [`agent_demo/`](agent_demo/) — Real live Claude Code (`claude-opus-5-6`) zero-source binary rebuild (`metrics_bin` `110 -> 385`) and in-session synthesis (`coprime.krn` -> `24463`) artifacts & full transcript ([`agent_demo/transcript.md`](agent_demo/transcript.md)).
- [`ffi_demo/`](ffi_demo/) — Minimal standalone C-ABI FFI prototype (`karyon_ffi.py`), shared-object POSIX socket shim (`libkaryon_net.c`), and minimal HTTP responder (`http_server.krn`).
- [`kterm/`](kterm/) — Clean-room Wayland terminal emulator written in Karyon (`kterm.krn`, 39 functions, 22 C-ABI externs, 48 KB C shim) built with the extended systems compiler (`ksc.py`, Format `2.2-sys` compact binary+zstd `KIDX` v2 index & `--scope`/`--effect` call-graph queries).
- [`rust_demo/`](rust_demo/) & [`rattle_demo/`](rattle_demo/) — Self-carrying chromatin container prototypes (`2.1-rust` and `2.1-rattle` with `.karyon.proof` formal proof slices) applied to Rust and Rattle.
- [`playground.js`](playground.js) — Independent browser Karyon -> self-carrying WebAssembly (`.wasm`) compiler, binary inspector, lazy unfolder, and patcher.
- [`paper/`](paper/) — Academic arXiv-format LaTeX preprint (`karyon_arxiv.tex`, `references.bib`, `karyon_arxiv.pdf`).
- [`video/`](video/) — Animated 1080p explainer renderer (`render_explainer.py`, `karyon_explainer.mp4`).

## Author

David Kaplan · Origin Technology (`{david@originhq.com, davkaplan@gmail.com}`)
