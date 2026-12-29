# Self-Carrying Chromatin Containers (with Karyon)

**Format- and language-agnostic native executables that carry their own lazily readable source slices, semantic interface index, build provenance, and optional formal proofs—with zero runtime memory overhead.**

- **Research Blog Post (with live WebAssembly `KaryonDbg` debugger & demo videos):** [Beyond Human Ergonomics: Programming Languages in the Era of AI](https://www.originhq.com/research/karyon-self-carrying-binaries)
- **Academic Preprint (PDF):** [`paper/karyon_arxiv.pdf`](paper/karyon_arxiv.pdf) — *Self-Carrying Chromatin Containers: Executable-Embedded Lazy Source Folding for AI-Maintained Native Software*
- **Open Wire Specification (prompt-ready for agents):** [`CONTAINER_SPEC.md`](CONTAINER_SPEC.md)

---

## The Core Idea: Self-Carrying Chromatin Containers

Standard ahead-of-time (AOT) compilation is one-way: once compiled to native machine code, high-level types, effects, contracts, and source structure are stripped away. Handing an autonomous coding agent a deployed executable means either hunting down the matching Git repository, commit, and build flags—or spending tens to hundreds of thousands of context tokens disassembling `.text`.

Drawing inspiration from **eukaryotic chromatin folding** (carrying the compressed genome inside the cell while keeping ~95% folded away until a specific gene is transcribed), a **self-carrying chromatin container** embeds four non-loadable sections directly inside a compiled native executable alongside its loadable machine code:

| Section | Role | Runtime RAM |
|---|---|---:|
| **`.karyon.idx`** | Seekable pre-parsed semantic interface index (`KIDX` v2 compact binary + `zstd`): function signatures, effect sets, contracts, 256-bit alpha-normalized content hashes, static call-graph adjacency lists, and exact byte offsets into `.karyon.ast`. | `0 B` |
| **`.karyon.ast`** | Independently compressed per-function source slices (`zstd -12`), allowing an agent to seek via unbuffered `os.pread` and **lazily unfold** only the single function it needs without touching `.text` or unrelated code. | `0 B` |
| **`.karyon.prov`** | Build provenance (`compiler`, `opt_flags`, `link_flags`, `target_arch`), Merkle root over all function hashes, and a SHA-256 digest binding the container to every loadable (`SHF_ALLOC`) executable section. | `0 B` |
| **`.karyon.proof`** *(optional)* | Independently seekable formal proof slices (demonstrated with Anthropic's **Rattle / AnTT** verification stack). | `0 B` |

### Why This Architecture Matters
- **Format-agnostic:** Reference native implementation binds to Linux **ELF64** (non-`SHF_ALLOC` sections, mapped outside `PT_LOAD` segments so the OS loader ignores them at launch), and our live browser debugger targets **WebAssembly** custom sections. The same layout maps cleanly to Windows **PE/COFF** and macOS **Mach-O**.
- **Language-agnostic:** Works directly on real memory-safe systems languages—this repo includes end-to-end prototypes for **Rust** (`rust_demo/`, Format `2.1-rust`), **Anthropic's Rattle / AnTT** (`rattle_demo/`, Format `2.1-rattle`), and **Karyon** (`karyon.py`, `kterm/ksc.py`, Format `2.2-sys`). Agents inspect and patch in the binary's *native* language.
- **Vertical context folding beats syntax golf:** Horizontal syntax compression (e.g., APL/Jelly) saves ~1.5×–5× at the cost of BPE friction and zero error-detecting redundancy. Chromatin folding + call-graph scoping (`--scope <symbol> --depth <N>`) delivers **100×–589×** context reduction over `.text` disassembly (e.g., inspecting `sgr_apply` in 39-function `kterm` costs **478 BPE tokens** vs. **281,559 tokens** of `x86_64` disassembly, and lazily unfolding `default_bg` reads just **42 of 9,668 compressed bytes = 0.43%**).
- **Zero-helper-script interoperability:** Because the container is an open wire format ([`CONTAINER_SPEC.md`](CONTAINER_SPEC.md)), an AI coding agent given *only* a compiled Rust chromatin binary and the spec can write its own `os.pread` reader, unfold one function, patch it, recompile with `rustc`, and repack a verified binary on the first try.

---

## Live Agent Demos (Zero Source Files on Disk)

Screen-recorded interactive sessions (model-waiting periods accelerated 4×–6×, pauses on key outputs) in [`agent_demo/`](agent_demo/):

1. **Spec-Only Rust Binary Patch (No Helper Scripts):** Codex (`gpt-6.3-astra`) given *only* `metrics_rs_bin` and `CONTAINER_SPEC.md` patches `score_item` (`x * 2` → `x * x`), rebuilds `./metrics_rs_v2` (`110` → `385`), and passes all 6 integrity checks — [Video](agent_demo/astra_demo1_spec_only_rust.mp4) · [Transcript](agent_demo/astra_demo1_transcript.txt)
2. **Zero-Source Karyon Binary Patch:** Codex (`gpt-6.3-astra`) inspects `metrics_bin`, lazily unfolds `score_item`, patches and verifies `./metrics_v2` (`110` → `385`) — [Video](agent_demo/astra_demo2_karyon_patch.mp4) · [Transcript](agent_demo/astra_demo2_transcript.txt)
3. **Live `kterm` Wayland Terminal Retheme:** Claude Code (`Opus 5.6`) given only the compiled `./kterm` binary and `ksc.py` unfolds `default_bg` (`42 / 9,668 B`), rethemes the live Wayland terminal from dark slate (`#14171F`) to forest green (`#228B22`), and passes all 6 Format-`2.2-sys` checks — [Video](agent_demo/claude_demo3_kterm_patch.mp4) · [Transcript](agent_demo/claude_demo3_transcript.txt)

---

## Karyon (Reference Toy Language & `kterm` Wayland Terminal)

To prototype, ablate, and stress-test every mechanism of the container without modifying a production compiler frontend, this repo also includes **Karyon** (Greek: *nucleus*)—a minimal canonical S-expression systems language with strict static types, explicit effect annotations (`alloc`, `write`, `io`, `sys`), `pre`/`post` contracts, 256-bit alpha-normalized + Tarjan SCC content hashing, and a two-tier LLVM AOT backend (`clang -O0` / `clang -O3 -march=native`).

To push beyond microbenchmarks, [`kterm/`](kterm/) implements a clean-room **Wayland terminal emulator** in Karyon (39 functions, 22 C-ABI externs, 48 KB C shim for Wayland/`xkbcommon`/FreeType2/Linux PTYs), compiled with the extended systems compiler (`kterm/ksc.py`) using Format `2.2-sys` (`KIDX` v2 binary+zstd index, static call-graph `--scope` queries, and saved `link_flags` for offline zero-source rebuilds).

> **Explicit Safety Note:** Karyon is a research sandbox language and is **not memory-safe** (buffer `get`/`put` operations perform no bounds checks, `free` does not guard against use-after-free/double-free, and signed division/remainder by zero or `INT64_MIN / -1` inherit LLVM UB). Production use of self-carrying chromatin containers belongs on memory-safe languages like **Rust** (`rust_demo/`) or **Rattle** (`rattle_demo/`). See [`DESIGN.md`](DESIGN.md) and [`SPEC.md`](SPEC.md) for exact semantics and limitations.

---

## Quick Start

Requirements: Python 3.14+ (stdlib `compression.zstd`), `clang`, GNU `objcopy` (`binutils`), Linux `x86_64` (plus `rustc` for `rust_demo/` and Wayland/FreeType2 dev libs for `kterm/`).

```bash
# 1. Run compiler soundness & container verifier regression tests
python3 test_karyon.py

# 2. Rust self-carrying chromatin container (Format 2.1-rust)
python3 rust_demo/karyon_rs.py build rust_demo/metrics.rs -o metrics_rs_bin
./metrics_rs_bin                               # 110
python3 rust_demo/karyon_rs.py inspect --agent metrics_rs_bin
python3 rust_demo/karyon_rs.py unfold metrics_rs_bin score_item
python3 rust_demo/karyon_rs.py verify metrics_rs_bin

# 3. Karyon reference compiler & chromatin CLI
python3 karyon.py build bench/sieve.krn -o sieve_bin --tier release
./sieve_bin                                    # 348513
python3 karyon.py verify sieve_bin
python3 karyon.py inspect --agent sieve_bin    # seeks straight to .karyon.idx + .karyon.prov
python3 karyon.py unfold sieve_bin count_primes
python3 karyon.py view sieve_bin --fn count_primes

# 4. Build & inspect kterm with call-graph scoping (Format 2.2-sys, KIDX v2)
python3 kterm/test_kterm.py                    # builds libkterm_sys.so + kterm and runs tests
python3 kterm/ksc.py inspect --agent kterm/kterm --scope sgr_apply --depth 1
python3 kterm/ksc.py unfold kterm/kterm default_bg
python3 kterm/ksc.py verify kterm/kterm
```

---

## Repository Contents

- [`CONTAINER_SPEC.md`](CONTAINER_SPEC.md) — Format-agnostic self-carrying chromatin container wire specification (`2,631` real BPE tokens, including Format `2.2-sys` binary `KIDX` v2 and call-graph scoping).
- [`paper/`](paper/) — Academic arXiv-format LaTeX preprint (`karyon_arxiv.tex`, `references.bib`, [`karyon_arxiv.pdf`](paper/karyon_arxiv.pdf)).
- [`rust_demo/`](rust_demo/) & [`rattle_demo/`](rattle_demo/) — Self-carrying chromatin container prototypes (`2.1-rust` and `2.1-rattle` with `.karyon.proof` formal proof slices) applied to Rust and Anthropic's Rattle/AnTT.
- [`kterm/`](kterm/) — Clean-room Wayland terminal emulator in Karyon (`kterm.krn`, 39 functions, 22 C-ABI externs, 48 KB C shim) + extended systems compiler (`ksc.py`, Format `2.2-sys` compact binary+zstd `KIDX` v2 index & `--scope`/`--effect` call-graph queries).
- [`karyon.py`](karyon.py) — Reference Karyon parser, static type/effect/contract checker, 256-bit alpha-normalized + Tarjan SCC content hasher, two-tier LLVM IR compiler, and seekable ELF64 container CLI (`check`, `build`, `inspect`, `unfold`, `view`, `patch`, `verify`).
- [`SPEC.md`](SPEC.md) — Complete prompt-ready Karyon language specification (`1,274` real BPE tokens, including `ksc.py` systems extensions).
- [`DESIGN.md`](DESIGN.md) — Architecture, ELF64 section layout, integrity model, and limitations.
- [`agent_demo/`](agent_demo/) — Paced live screen recordings, transcripts, and artifacts from interactive Codex (`gpt-6.3-astra`) and Claude Code (`Opus 5.6`) zero-source patching demos.
- [`bench/`](bench/), [`run_benchmarks.py`](run_benchmarks.py), [`tokenize_bench.py`](tokenize_bench.py), [`RESULTS.md`](RESULTS.md) — Reproducible runtime, compile-latency, container-size, real 128K BPE token (including APL/J/BQN/Jelly comparisons), and fault-injection benchmarks.
- [`playground.js`](playground.js) — Browser Karyon → self-carrying WebAssembly (`.wasm`) compiler, binary inspector, disassembler, lazy unfolder, and patcher powering **KaryonDbg** on the blog post.
- [`ffi_demo/`](ffi_demo/) — Standalone C-ABI FFI prototype (`karyon_ffi.py`), POSIX socket shim (`libkaryon_net.c`), and minimal HTTP responder (`http_server.krn`).
- [`test_karyon.py`](test_karyon.py) — Soundness, hashing, codegen, and tamper-detection regression tests.

## License & Author

MIT License — see [`LICENSE`](LICENSE).  
David Kaplan · Origin Technology (`{david@originhq.com, davkaplan@gmail.com}`)
