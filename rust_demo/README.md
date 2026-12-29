# Karyon Container Applied to Memory-Safe Rust (`rust_demo/`)

This experiment tests whether Karyon's three-section non-`ALLOC` ELF64 container (`.karyon.idx`, `.karyon.ast`, `.karyon.prov`) works directly on **standard, memory-safe Rust binaries** compiled with `rustc -C opt-level=3 -C target-cpu=native`.

## What Works (`karyon_rs.py`)
- **`build`**: Parses top-level Rust `fn` items (plus module preamble), compiles via `rustc -C opt-level=3 -C target-cpu=native`, packs independently `zstd` (level 12) compressed per-function slices into `.karyon.ast`, writes a seekable chromatin interface index into `.karyon.idx`, and records the `SHF_ALLOC` section digest + Merkle root into `.karyon.prov` (`format: "2.1-rust"`, `SHF_ALLOC == 0`).
- **`inspect --agent`**: Uses unbuffered `os.pread` to read only ELF headers + `.karyon.idx` + `.karyon.prov` (`0.045–0.058 ms` in-process on `4.35–4.38 MB` Rust binaries; never reads `.text`).
- **`unfold`**: Uses unbuffered `os.pread` + single-frame `zstd` decompression to unpack a single Rust function slice (e.g., `51 / 327 B` for `score_item` in `metrics.rs`).
- **`verify`**: Verifies `SHF_ALLOC == 0`, `alloc_sections_sha256`, `target_arch` vs ELF `e_machine`, contiguous single-frame `zstd` slices, Merkle root, and `.karyon.idx` parity.
- **`patch`**: Offline binary-to-binary rebuild via `rustc` with zero `.rs` source files on disk (`metrics.rs`: `110 -> 385`).

## Measured Results (`rust_experiment_results.json` & `ripgrep_bench/benchmark_results.json`)

| Rust Binary | Base ELF | Disk Δ | `.ast` zstd | Retrieval Payload (151.9K BPE) | `os.pread` | Output / Outcome |
|---|---:|---:|---:|---:|---:|---|
| `metrics.rs` (unstripped) | 4,354,080 B | +1,464 B (0.03%) | 327 B | 124 tokens | — | `110 -> 385` |
| `sieve.rs` (unstripped) | 4,354,432 B | +1,328 B (0.03%) | 393 B | 96 tokens | 0.047 ms | `348513` |
| `mandelbrot.rs` (unstripped) | 4,354,624 B | +1,392 B (0.03%) | 440 B | 110 tokens | 0.045 ms | `108635` |
| `matmul.rs` (unstripped) | 4,382,848 B | +2,128 B (0.05%) | 642 B | 180 tokens | 0.058 ms | `3382138.612070` |
| **`ripgrep` 16.0.0 (stripped, 10 crates)** | **4,627,528 B** | **+955 KB (20.6%)** | **537 KB** | **419–822 tokens** | **0.62 ms** | **2,854 fns; 7.1s offline patch + Ed25519** |

## Multi-Crate Cargo Workspaces (`chromatin_cargo.py`)
`chromatin_cargo.py` applies Format `2.3-chromatin` (`KAST` trained zstd dict + 45-shard `KIDX` v3 + Binary Fuse Filters + optional `.karyon.sem` + Ed25519 signing) to multi-crate Cargo workspaces like `BurntSushi/ripgrep` v16.0.0 (commit `496a9db8af`, 10 workspace crates, 81 application `.rs` files, 50,372 LOC, 2,854 extracted functions):
- **Security model:** `patch` requires `--verify-pubkey <pub.pem>` (or explicit `--trust-unsigned-input` for trusted local research artifacts), jails all extracted paths to the temporary directory, and runs a fixed local `cargo build --release --offline --locked --bin <name>` command against a separately provisioned vendor snapshot verified by `Cargo.lock` (never executing untrusted `build_cmd` metadata from provenance).
- **Explicit Trade-Offs:** Effect tags (`alloc`, `write`, `io`, `sys`) are local regex heuristics rather than compiler-enforced transitive effects, call-graph edges are approximate lexical matches, and Cargo rebuilds execute `build.rs` / proc-macros so offline rebuilding should only be run on trusted binaries in isolated environments.
