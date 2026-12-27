# Karyon Architecture & Design Specification

Karyon (Greek: *nucleus*) is an experimental canonical systems language and self-carrying ELF64 binary container designed around autonomous AI agents inspecting, verifying, and evolving compiled native executables.

## 1. Core Design Goals

1. **Native AOT execution speed**: Direct LLVM IR lowering compiled via `clang -O3 -march=native` with `internal` linkage for `krn_*` functions (preventing duplicate codegen and enabling inlining/specialization, with `--no-fma` toggling LLVM FMA `contract` flags).
2. **Self-carrying non-loadable ELF64 container**: Three custom sections (`.karyon.idx`, `.karyon.ast`, `.karyon.prov`) packed with `SHF_ALLOC` unset so the OS loader ignores them at process launch.
3. **True lazy seeking and unfolding ("chromatin index")**: `.karyon.ast` stores each function's canonical source compressed independently with `zstd` (level 12), indexed by `(ast_offset, ast_zstd_len)` inside `.karyon.idx`. `inspect` reads `.karyon.idx` and `.karyon.prov` directly via unbuffered `os.pread` without reading `.text` or decompressing any function bodies; `unfold` issues an unbuffered `os.pread` at `sh_offset + ast_offset` and single-frame decompresses only that function's slice.
4. **Alpha-normalized 256-bit content hashing**: Lexical scope-aware positional normalization (`$0`, `$1`, ...) over parameters, `let`/`mut`, `for`, `do`, `if` branches, and `while` bodies, plus Tarjan SCC cycle hashing for mutually recursive groups (breaking structural ties by function name in codepoint order), producing full 64-hex SHA-256 function hashes and a 256-bit module Merkle root.
5. **Static effect annotations & pure contracts**: Explicit effect sets `E ⊆ {alloc, write, io}` enforced transitively across calls (`put` requires `write`, making `()` genuinely free of allocation, I/O, and buffer writes; note `()` still permits local `mut` mutation and reads from caller-supplied buffers). Pure `pre`/`post` contracts trap with JSON diagnostics (exit 101) in Tier 0 (`fast`) and are cleanly elided in Tier 1 (`release`) without emitting `@llvm.assume`.
6. **Structured JSON diagnostics**: All parser, type/effect checker, verifier, and CLI argument errors emit machine-readable JSON and exit with status 1.

## 2. ELF64 Section Layout

| Section | Format | Flags | Purpose |
|---|---|---|---|
| `.karyon.idx` | JSON | Non-`ALLOC`, `readonly` | Function interfaces, 256-bit hashes, effects, contracts, and byte slice offsets into `.karyon.ast` |
| `.karyon.ast` | Concatenated per-fn `zstd` slices | Non-`ALLOC`, `readonly` | Canonical source slices lazily sought and unfolded one function at a time |
| `.karyon.prov` | JSON | Non-`ALLOC`, `readonly` | Module Merkle root, `alloc_sections_sha256` over every `SHF_ALLOC` ELF section (in table order), tier, target architecture, compiler version, optional `snapshot_uri` |

### Integrity & Strip Semantics
- `karyon verify` checks `SHF_ALLOC == 0` and uniqueness on all `.karyon.*` sections, recomputes `alloc_sections_sha256` over every `SHF_ALLOC` ELF section (note: this hashes `SHF_ALLOC` sections, not ELF/program headers or entry points), validates format version (`2.1`, with legacy `2.0` verification retained for preserved historical artifacts), `target_arch` vs. ELF `e_machine`, and strict provenance schema consistency (rejecting boolean offsets, invalid lengths, or non-zero AST byte counts on stripped binaries), validates every individual per-function slice (contiguous non-overlapping partition, exact single `zstd` frame with zero trailing `unused_data`, parsed function name matching its index entry), recomputes the 256-bit Merkle root, and cross-checks every `.karyon.idx` interface field against the AST.
- Under `--no-embed`, both `.karyon.ast` and `.karyon.idx` are omitted and `verify` reports `"ast_merkle_verified": "skipped_stripped"`. Note that `--no-embed` does not strip native symbol tables or Tier-0 `.rodata` contract trap strings; full confidentiality requires Tier-1 builds plus symbol stripping.
- GNU `strip --strip-all` preserves `.karyon.*`; `llvm-strip --strip-all` removes them.
- Without external cryptographic signatures or reproducible builds, self-contained digests detect accidental corruption and partial tampering rather than adversarial replacement of both `.text` and `.karyon.prov`.

## 3. Explicit Limitations
- **Not memory-safe**: `get`/`put` perform no bounds checks; `free` does not guard against use-after-free or double-free; `calloc` return values are unchecked.
- **Unchecked arithmetic**: Signed integer division/remainder by zero, `INT64_MIN / -1`, `INT64_MIN % -1`, and out-of-range `f2i` inherit LLVM UB semantics (counted `for` steps use `@llvm.sadd.with.overflow.i64` to avoid boundary wraparound).
- **Offline rebuild, not live patching**: `karyon patch` reconstructs the module AST, substitutes the target function, typechecks, and recompiles a fresh binary via `clang`.
- **Single-module prototype**: No multi-module imports, strings, structs, or external snapshot store are implemented in `karyon.py` (see `ffi_demo/` for a minimal C-ABI FFI prototype).
