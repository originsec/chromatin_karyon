# Self-Carrying Chromatin Containers (with Karyon)

**Format- and language-agnostic native executables that carry their own lazily readable source slices, semantic interface index, build provenance, and optional formal proofs—with zero runtime memory overhead.**

- **Research Blog Post (with live WebAssembly `KaryonDbg` debugger & demo videos):** [Beyond human ergonomics: Self-carrying chromatin containers for malleable software](https://www.originhq.com/research/self-carrying-chromatin-containers)
- **Paper (PDF):** [`paper/chromatin_kaplan2027.pdf`](paper/chromatin_kaplan2027.pdf) — *Self-Carrying Chromatin Containers: Format-Agnostic, Lazily Unfoldable Executables*
- **Open Wire Specification (prompt-ready for agents):** [`CONTAINER_SPEC.md`](CONTAINER_SPEC.md)

---

## The Core Idea: Self-Carrying Chromatin Containers

Standard ahead-of-time (AOT) compilation is one-way: once compiled to native machine code, high-level types, effects, contracts, and source structure are stripped away. Handing an autonomous coding agent a deployed executable means either hunting down the matching Git repository, commit, and build flags—or spending tens to hundreds of thousands of context tokens disassembling `.text`.

Drawing inspiration from **eukaryotic chromatin folding** (keeping DNA tightly packed in the nucleus while regulatory mechanisms control selective transcription), a **self-carrying chromatin container** embeds three mandatory plus two optional non-loadable sections directly inside a compiled native executable alongside its loadable machine code:

| Section | Role | Runtime RAM |
|---|---|---:|
| **`.idx`** | Seekable pre-parsed semantic interface index (JSON or compact/sharded binary + `zstd`): function signatures, effect sets, contracts, 256-bit content hashes, static call-graph adjacency lists, Binary Fuse Filters, and exact byte offsets into `.ast`. | `0 B` |
| **`.ast`** | Independently compressed per-function source slices (`zstd -12`, with optional trained dictionary), allowing an agent to seek via unbuffered `os.pread` and **lazily unfold** only the single function it needs without touching `.text` or unrelated code. | `0 B` |
| **`.prov`** | Build provenance (`compiler`, `opt_flags`, `link_flags`, `target_arch`), Merkle root over all function hashes, runtime-plane SHA-256 digests (`alloc_sections_sha256`, `elf_runtime_sha256`), and optional Ed25519 publisher signature. | `0 B` |
| **`.proof`** *(optional)* | Independently seekable formal proof slices (demonstrated with Anthropic's **Rattle / AnTT** verification stack). | `0 B` |
| **`.sem`** *(optional, regeneratable)* | Non-authoritative semantic routing cache (1-bit packed vectors + 16 B/fn AST MinHash), bound to `idx_sha256` and excluded from core Ed25519 signing so future models can re-embed offline from `.ast` without touching `.text` or invalidating publisher signatures. | `0 B` |

*(The reference ELF64 prototype scripts in this repository namespace these five logical sections under `.karyon.*`.)*

### Why This Architecture Matters
- **Format-agnostic:** Reference native implementation binds to Linux **ELF64** (non-`SHF_ALLOC` sections strictly outside `PT_LOAD` segments so zero declared loadable segment bytes are added), and our live browser debugger targets **WebAssembly** custom sections. The same layout maps cleanly to Windows **PE/COFF** and macOS **Mach-O**.
- **Language-agnostic:** Works directly on real memory-safe systems languages—this repo includes end-to-end prototypes for **Rust** (`rust_demo/karyon_rs.py`, Format `2.1-rust`, plus multi-crate Cargo workspace tooling `rust_demo/chromatin_cargo.py` tested on 10-crate, 50,372-LOC, 2,854-function `BurntSushi/ripgrep` v16.0.0), **Anthropic's Rattle / AnTT** companion proofs (`rattle_demo/`, Format `2.1-rattle`), and **Karyon** (`karyon.py`, `kterm/ksc.py`, Format `2.2-sys`), plus scaled dictionary/sharded/signed containers (`chromatin_scale/`, Format `2.3-chromatin`). Agents inspect and patch in the binary's *native* language.
- **Lossless dictionary folding + probabilistic routing at scale:** Keeping `.karyon.ast` 100% lossless with an optional 2–4 KB trained `zstd` dictionary (`KAST`, saving **24.0%** net on `kterm` and **18.9%–21.6%** on 1,000 distinct Python 3.14 stdlib functions) while confining probabilistic structures to the routing plane (sharded 64-fn `KIDX` v3, 12-bit 3-wise Binary Fuse Filters, model-agnostic `micro_tags`, and optional `.karyon.sem`) preserves deterministic canonical recovery and sub-millisecond single-shard lookups (`0.54 ms` at 50,000 synthetic records vs. `411 ms` monolithic decode).
- **Optional Ed25519 provenance signing:** `.karyon.prov` supports optional RFC 8032 Ed25519 signatures over `elf_runtime_sha256`, `idx_sha256`, `ast_sha256`, and `merkle_root` (`verify --pubkey`), authenticating the builder and blocking simultaneous-replacement forgery while still allowing offline `reindex-sem` upgrades.
- **Vertical context folding vs. syntax golf:** Horizontal syntax compression (e.g., APL/Jelly) targets character density at the cost of BPE friction and reduced static checking. Chromatin folding + call-graph scoping (`--scope <symbol> --depth <N>`) cuts selected retrieval payloads dramatically over full source or `.text` disassembly (e.g., `default_bg` scoped + unfolded in 39-function `kterm` is **589 BPE tokens** vs. **277,712** for `.text` disassembly; `Searcher::search_reader` in 2,854-function `ripgrep` is **822 BPE tokens** vs. **417,517** full source and **21.98M** disassembly).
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

Requirements: Python 3.14+ (stdlib `compression.zstd`), `clang`, GNU `objcopy` (`binutils`), Linux `x86_64` (plus `numpy` and `cryptography` for `chromatin_scale/`, `rustc`/`cargo` for `rust_demo/`, and Wayland/FreeType2 dev libs for `kterm/`).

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

# 4. Inspect & test kterm with call-graph scoping (Format 2.2-sys, KIDX v2; see kterm/README.md for shim build)
python3 kterm/test_kterm.py                    # verifies built kterm binary and runs 6 end-to-end checks
python3 kterm/ksc.py inspect --agent kterm/kterm --scope sgr_apply --depth 1
python3 kterm/ksc.py unfold kterm/kterm default_bg
python3 kterm/ksc.py verify kterm/kterm
# 5. Scaled chromatin containers (KAST dict, sharded KIDX v3, Binary Fuse, .karyon.sem, Ed25519 signing)
python3 chromatin_scale/test_chromatin_v3.py
python3 chromatin_scale/bench_scale.py
```

---

## Repository Contents

- [`CONTAINER_SPEC.md`](CONTAINER_SPEC.md) — Format-agnostic self-carrying chromatin container wire specification.
- [`chromatin_scale/`](chromatin_scale/) — Scaled chromatin container engine (`chromatin_v3.py`, exact 12-bit 3-wise Binary Fuse Filter `binary_fuse.py`, P0/P1 regression suite `test_chromatin_v3.py`, and honest level-matched scale benchmarks `bench_scale.py` / `scale_benchmark_results.json`): dictionary-folded `KAST`, sharded `KIDX` v3 + micro-tags, optional regeneratable `.karyon.sem`, complete `elf_runtime_sha256`, and optional Ed25519 provenance signing.
- [`paper/`](paper/) — Paper and LaTeX source (`chromatin_kaplan2027.tex`, `references.bib`, [`chromatin_kaplan2027.pdf`](paper/chromatin_kaplan2027.pdf)).
- [`rust_demo/`](rust_demo/) & [`rattle_demo/`](rattle_demo/) — Self-carrying chromatin container prototypes (`2.1-rust` single-file `karyon_rs.py`, `2.3-chromatin` multi-crate Cargo `chromatin_cargo.py` + `ripgrep` benchmark data, and `2.1-rattle` companion `.karyon.proof` slices checked with Anthropic's `antt`).
- [KaryonOS](karyon_uefi/) — Matthew Palma’s bootable UEFI desktop. Trace a running program in the AST viewer, edit the desktop or window manager, and keep your changes across reboots.
- [Blood Moon](blood_demo/) — Unfold a Blood function from a WebAssembly module, edit gravity in the browser, and watch the particles change course.
- [`kterm/`](kterm/) — Clean-room Wayland terminal emulator in Karyon (`kterm.krn`, 39 functions, 22 C-ABI externs, 48 KB C shim) + extended systems compiler (`ksc.py`, Format `2.2-sys` compact binary+zstd `KIDX` v2 index & `--scope`/`--effect` call-graph queries).
- [`karyon.py`](karyon.py) — Reference Karyon parser, static type/effect/contract checker, 256-bit alpha-normalized + Tarjan SCC content hasher, two-tier LLVM IR compiler, and seekable ELF64 container CLI (`check`, `build`, `inspect`, `unfold`, `view`, `patch`, `verify`).
- [`SPEC.md`](SPEC.md) — Complete prompt-ready Karyon language specification (`1,274` real BPE tokens, including `ksc.py` systems extensions).
- [`DESIGN.md`](DESIGN.md) — Architecture, ELF64 section layout, integrity model, and limitations.
- [`agent_demo/`](agent_demo/) — Paced live screen recordings, transcripts, and artifacts from interactive Codex (`gpt-6.3-astra`) and Claude Code (`Opus 5.6`) zero-source patching demos.
- [`bench/`](bench/), [`run_benchmarks.py`](run_benchmarks.py), [`tokenize_bench.py`](tokenize_bench.py), [`RESULTS.md`](RESULTS.md) — Reproducible runtime, compile-latency, container-size, real 151,936-vocab BPE token (`qwen2` pretokenizer, including APL/J/BQN/Jelly snippet comparisons), and fault-injection benchmarks.
- [`playground.js`](playground.js) — Browser Karyon → self-carrying WebAssembly (`.wasm`) compiler, binary inspector, disassembler, lazy unfolder, and patcher powering **KaryonDbg** on the blog post.
- [`ffi_demo/`](ffi_demo/) — Standalone C-ABI FFI prototype (`karyon_ffi.py`), POSIX socket shim (`libkaryon_net.c`), and minimal HTTP responder (`http_server.krn`).
- [`test_karyon.py`](test_karyon.py) — Soundness, hashing, codegen, and tamper-detection regression tests.

## License

**MIT License** — `Copyright (c) 2026 David Kaplan, Origin Technology` — see [`LICENSE`](LICENSE).

## Cite

If you use this code or build upon the concept of **self-carrying chromatin containers** in your research, tools, or products, please cite this work (machine-readable metadata is also provided in [`CITATION.cff`](CITATION.cff)):

```bibtex
@misc{kaplan2027chromatin,
  author       = {David Kaplan},
  title        = {Self-Carrying Chromatin Containers: Format-Agnostic, Lazily Unfoldable Executables},
  howpublished = {Origin Technology Research Preprint, \url{https://github.com/originsec/chromatin_karyon}},
  year         = {2027},
  month        = jan
}
```

David Kaplan · Origin Technology (`{david@originhq.com, davkaplan@gmail.com}`)
