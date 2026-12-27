# Karyon Container Applied to Memory-Safe Rust (`rust_demo/`)

This experiment tests whether Karyon's three-section non-`ALLOC` ELF64 container (`.karyon.idx`, `.karyon.ast`, `.karyon.prov`) works directly on **standard, memory-safe Rust binaries** compiled with `rustc -C opt-level=3 -C target-cpu=native`.

## What Works (`karyon_rs.py`)
- **`build`**: Parses top-level Rust `fn` items (plus module preamble), compiles via `rustc -C opt-level=3 -C target-cpu=native`, packs independently `zstd` (level 12) compressed per-function slices into `.karyon.ast`, writes a seekable chromatin interface index into `.karyon.idx`, and records the `SHF_ALLOC` section digest + Merkle root into `.karyon.prov` (`format: "2.1-rust"`, `SHF_ALLOC == 0`).
- **`inspect --agent`**: Uses unbuffered `os.pread` to read only ELF headers + `.karyon.idx` + `.karyon.prov` (`0.045–0.058 ms` in-process on `4.35–4.38 MB` Rust binaries; never reads `.text`).
- **`unfold`**: Uses unbuffered `os.pread` + single-frame `zstd` decompression to unpack a single Rust function slice (e.g., `51 / 327 B` for `score_item` in `metrics.rs`).
- **`verify`**: Verifies `SHF_ALLOC == 0`, `alloc_sections_sha256`, `target_arch` vs ELF `e_machine`, contiguous single-frame `zstd` slices, Merkle root, and `.karyon.idx` parity.
- **`patch`**: Offline binary-to-binary rebuild via `rustc` with zero `.rs` source files on disk (`metrics.rs`: `110 -> 385`).

## Measured Results (`rust_experiment_results.json`)

| Rust Binary | Clean ELF | Disk Δ | All 3 Secs | `.ast` zstd | `inspect --agent` (128K BPE) | `inspect` `os.pread` | Output |
|---|---:|---:|---:|---:|---:|---:|---:|
| `metrics.rs` | 4,354,080 B | +1,464 B (0.03%) | 2,070 B | 327 B | 124 tokens | — | `110 -> 385` |
| `sieve.rs` | 4,354,432 B | +1,328 B (0.03%) | 1,939 B | 393 B | 96 tokens | 0.047 ms | `348513` |
| `mandelbrot.rs` | 4,354,624 B | +1,392 B (0.03%) | 1,995 B | 440 B | 110 tokens | 0.045 ms | `108635` |
| `matmul.rs` | 4,382,848 B | +2,128 B (0.05%) | 2,760 B | 642 B | 180 tokens | 0.058 ms | `3382138.612070` |

## Explicit Trade-Offs & Scope Limits
- **Gained over Karyon language**: Full Rust memory safety (borrow checker, ownership, slice bounds checks) and mature LLVM optimization.
- **Lost / not yet implemented in `karyon_rs.py`**: Effect tags (`alloc`, `write`, `io`, `unsafe`) are local regex heuristics rather than a compiler-enforced transitive effect system; hashes are whitespace-normalized per-function SHA-256 rather than alpha-normalized SCC dependency hashes; and `karyon_rs.py` handles single-file `rustc` programs rather than multi-crate `Cargo.toml` / `Cargo.lock` workspaces (which would need bundled crate sources or a `snapshot_uri`).
