# Self-Carrying Chromatin Container Specification

A **self-carrying chromatin container** embeds a compact, seekable semantic interface index, independently compressed per-function source slices, build provenance with runtime-plane integrity digests, optional formal proof slices, and an optional semantic routing cache directly inside a compiled binary. All container payloads live in **non-loadable** (non-mapped) auxiliary storage so the OS or VM loader incurs **zero added loadable segment (`PT_LOAD`) bytes**.

---

## 1. Format-Agnostic Logical Model

Every chromatin container carries **three mandatory** logical sections plus **two optional** logical sections:

- **`.idx`** *(mandatory — JSON or compact binary)* — Seekable interface index containing container metadata (format identifier, language, module name, Merkle root(s), item order, optional preamble slice pointer) and per-function descriptors: symbol name, 256-bit content hash, signature/types, effect annotations or safety attributes, contracts, call-graph adjacency lists, and exact `(ast_offset, ast_zstd_len)` byte-range pointers into `.ast`.
- **`.ast`** *(mandatory — raw bytes)* — Concatenation of independently compressed **single-frame RFC 8878 Zstandard (`zstd`)** UTF-8 source slices (an optional module preamble slice plus one slice per function), optionally preceded by a small trained `zstd` dictionary header. Independent framing enables **lazy unfolding** of any single function without decompressing sibling functions.
- **`.prov`** *(mandatory — JSON)* — Provenance and integrity metadata: format identifier, language, module name, Merkle root(s), runtime-plane SHA-256 digest(s), target architecture, compiler version and flags, embedded byte counts, optional `snapshot_uri`, and optional Ed25519 publisher signature.
- **`.proof`** *(optional — raw bytes)* — Concatenation of independently compressed single-frame `zstd` companion formal proof modules (e.g., `.antt` modules), indexed from `.idx`.
- **`.sem`** *(optional — raw bytes)* — Non-authoritative, regeneratable semantic routing cache (packed 1-bit binary semantic vectors and optional token-trigram MinHash sketches), bound to `idx_sha256` for staleness detection and excluded from publisher signing so it can be rebuilt offline from `.ast` without touching machine code or invalidating signatures.

### Executable Format Bindings
- **ELF64 (Linux / BSD — native reference binding):** Non-loadable sections named `.idx`, `.ast`, `.prov`, and optionally `.proof` and `.sem`, with `SHF_ALLOC` (`0x2`) **unset** (`sh_addr = 0`, strictly outside all `PT_LOAD` segments). Attached via:
  ```bash
  objcopy --add-section <sec>=<file> --set-section-flags <sec>=contents,readonly <bin>
  ```
  Implementations may optionally apply a tool-specific namespace prefix (e.g., `.<ns>.idx`) if needed to avoid section-name collisions.
- **PE/COFF (Windows — proposed binding):** Non-mapped `IMAGE_DIRECTORY_ENTRY_DEBUG` entries (`AddressOfRawData = 0`, non-zero `PointerToRawData`) or a structured non-mapped trailing overlay outside `SizeOfImage`.
- **Mach-O (macOS / iOS — proposed binding):** Non-mapped `LC_NOTE` load commands with `data_owner[16]` set to `"idx"`, `"ast"`, `"prov"`, `"proof"`, or `"sem"` and `(offset, size)` payload pointers (ignored by `dyld`, covered by `codesign`).
- **WebAssembly (Browser / WASI — browser binding):** Standard Custom Sections (`section id = 0`) named `idx`, `ast`, `prov`, and optionally `proof` and `sem` (ignored by guest linear memory at instantiation per the WebAssembly specification).

---

## 2. ELF64 Wire Specification

### A. Unbuffered Lazy Access (`inspect` and `unfold`)
Tools MUST open the binary unbuffered (`open(path, "rb", buffering=0)`) and issue targeted `os.pread(fd, size, offset)` reads so `.text` and unread source slices are never read into memory during inspection or single-function unfolding:

1. Read the 64-byte ELF64 header: verify magic `\x7fELF`, class `2` (64-bit), and little-endian encoding `1`. Extract `e_machine` (`<H` at offset `18`), `e_shoff` (`<Q` at `40`), `e_shentsize` (`<H` at `58`), `e_shnum` (`<H` at `60`), and `e_shstrndx` (`<H` at `62`).
2. Read the section header table (`e_shnum * e_shentsize` bytes at `e_shoff`). Each 64-byte `Elf64_Shdr` unpacks as `<IIQQQQIIQQ`: `(sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize)`.
3. Read `.shstrtab` (header `e_shstrndx`) to resolve null-terminated section names.
4. **Inspect:** `pread` only `.prov` and `.idx` (or only the required shards when `.idx` is sharded). Never read `.text`, `.ast`, or `.proof`.
5. **Lazy Unfold:** Locate the target function entry in `.idx` by symbol name or unique hash prefix, issue a single `pread(fd, ast_zstd_len, ast_sh.sh_offset + ast_offset)`, and decompress that exact single RFC 8878 `zstd` frame (using the `.ast` trained dictionary when present). Reject multi-frame concatenations (`not dec.eof or dec.unused_data`) and skippable frames.

### B. Runtime-Plane Integrity Digests
Two complementary SHA-256 digests bind the container to the executable's loadable runtime bytes:

1. **Section-Level Loadable Digest (`alloc_sections_sha256`):** Compute SHA-256 over every ELF64 section in **section-table order** (`idx_i = 0, 1, ...`) where `(sh_flags & 0x2) != 0` (`SHF_ALLOC`):
   ```text
   for idx_i, sec in enumerate(section_table):
     if (sec.sh_flags & 0x2) != 0:
       sha256.update(pack("<I", idx_i))
       sha256.update(sec.name.encode("utf-8") + b"\x00")
       sha256.update(pack("<IQQ", sec.sh_type, sec.sh_addr, sec.sh_size))
       sha256.update(b"" if sec.sh_type == 8 else pread(fd, sec.sh_size, sec.sh_offset))  # 8 = SHT_NOBITS (.bss)
   ```
2. **Complete Loader-Plane Digest (`elf_runtime_sha256`):** Compute SHA-256 over:
   - the 64-byte ELF64 header with only the three section-header-table metadata fields (`e_shoff`, `e_shnum`, `e_shstrndx`) zero-masked;
   - the complete, ordered Program Header Table (`PT_LOAD`, `PT_INTERP`, `PT_DYNAMIC`, `PT_GNU_STACK`, `PT_GNU_RELRO`, etc.); and
   - every file-backed byte of every `PT_LOAD` segment (including inter-section gaps), while asserting that every chromatin container section lies strictly outside all `PT_LOAD` file ranges.

### C. `.idx` Schema and Encodings
`.idx` supports two representations sharing the same logical model—plain UTF-8 JSON for small modules, and a compact `zstd`-compressed binary encoding (flat or sharded) for larger codebases:

1. **JSON Encoding (Small Modules):**
   ```json
   {
     "format": "chromatin-1",
     "language": "rust",
     "module": "<name>",
     "merkle_root": "<64-hex>",
     "preamble_slice": {"ast_offset": 0, "ast_zstd_len": 12},
     "order": ["fn1", "fn2"],
     "functions": [{
       "name": "fn1",
       "hash": "<64-hex>",
       "signature": "fn fn1(...) -> ...",
       "params": "...",
       "ret": "...",
       "unsafe": false,
       "inferred_effects": [],
       "ast_offset": 12,
       "ast_zstd_len": 51
     }]
   }
   ```
   - **Source-Language Function Hashing (e.g., Rust):** `sha256(norm(fn_src))`, where `norm(s)` strips `//...` line comments, trims each line, drops blank lines, collapses internal whitespace runs to a single space, and joins with `\n`.
   - **Module Merkle Root:** `sha256(json_compact({"preamble_sha256": sha256(norm(preamble)), "functions": sorted([[name, hash], ...])}))` using `separators=(",", ":")`.
   - **AST-Native Languages (e.g., Karyon):** May omit `preamble_slice`, compute scope-safe alpha-normalized 256-bit SHA-256 hashes (with Tarjan SCC canonicalization for mutually recursive cycles), and compute `merkle_root = sha256("\n".join(f"{name}:{hash}" for name, hash in sorted(...)))`.
   - **Proof-Carrying Modules:** Add `"proof_merkle_root"` and `"proofs": [{"name": "Lib.antt", "hash": "<64-hex>", "proof_offset": 0, "proof_zstd_len": 310}]` referencing `.proof`.

2. **Compact Binary Encoding (Medium & Large Modules):**
   When JSON metadata would outgrow `.ast`, `.idx` stores a dense `zstd`-compressed binary table with 1-byte type tags, effect bitmasks, raw 32-byte binary SHA-256 hashes, `uleb128` varints, and integer-indexed static call-graph adjacency lists (`calls_fns`, `callers_fns`, `calls_externs`) for selective call-graph scoping (`--scope <fn_or_hash> --depth <N>` and `--effect <e>`).
   - **Sharded Mode (Large Binaries):** For executables with hundreds to tens of thousands of functions, name-sorted function records are partitioned into independently compressed 64-function shards behind a compact 32-byte header and directory (`[min_name, max_name]` shard bounds, `hash_prefix_map`, and optional shared shard dictionary). Two immutable **12-bit 3-wise Binary Fuse Filters** sit ahead of the shards: `sym_fuse` rejects absent symbols in $O(1)$ without touching any shard, and `tag_fuse` skips non-matching shards on keyword queries over deterministic build-time `micro_tags`.

### D. Dictionary-Folded `.ast`
To improve compression across many small functions without sacrificing single-function random access, `.ast` may optionally begin with a 12-byte dictionary header (`<4sBBHI`: magic, version, flags with `0x01` = `zstd`-compressed dictionary, reserved, `dict_zstd_len`) followed by a single-frame `zstd`-compressed trained dictionary (2–16 KB) and the concatenated independent single-frame `zstd` function slices. Every slice remains independently seekable and lossless, with whole-section `ast_sha256` plus per-function canonical `raw_sha256` and `raw_len` committed in `.idx`.

### E. `.prov` Schema and Optional Ed25519 Signing
```json
{
  "format": "chromatin-1",
  "language": "rust",
  "module": "<name>",
  "merkle_root": "<64-hex>",
  "alloc_sections_sha256": "<64-hex>",
  "elf_runtime_sha256": "<64-hex>",
  "compiler": "<compiler --version>",
  "target_arch": "x86_64",
  "opt_flags": ["-C", "opt-level=3", "-C", "target-cpu=native"],
  "ast_embedded": true,
  "ast_raw_bytes": 420,
  "ast_zstd_bytes": 327,
  "snapshot_uri": "chromatin+rust://merkle/<merkle_root>"
}
```
`target_arch` maps ELF `e_machine`: `62 -> "x86_64"`, `183 -> "aarch64"`, `243 -> "riscv64"`.

Publishers may attach an optional **RFC 8032 Ed25519 `"signature"`** object in `.prov` over a domain-separated canonical JSON subset of the core integrity fields (`alloc_sections_sha256`, `elf_runtime_sha256`, `idx_sha256`, `ast_sha256`, `ast_dict_sha256`, `preamble_sha256`, `merkle_root`, `language`, `module`, `target_arch`, `num_fns`, `ast_raw_bytes`, `format`). When a verifier receives a trusted `--pubkey`, it authenticates the Ed25519 signature and raw section digests **before** decompressing any `zstd` frames. Because `.sem` is excluded from the signed core, offline semantic re-indexing preserves publisher signatures.

### F. Optional Semantic Routing Cache (`.sem`)
`.sem` is an explicitly **non-authoritative** fifth section storing packed 1-bit binary semantic vectors (e.g., 32 B/fn at 256 dimensions) and optional 16 B/fn token-trigram AST MinHash sketches for near-duplicate discovery. Its header records `idx_sha256` and the embedder model identifier so tools detect staleness or model mismatch immediately, fall back cleanly to `tag_fuse` / `micro_tags`, and regenerate `.sem` offline directly from `.ast`.

---

## 3. Agent Verification & Offline Binary-to-Binary Patch Protocol

An agent can inspect, verify, patch, and rebuild a self-carrying binary with **zero external helper scripts**:

1. **Inspect & Lazy Unfold (zero `.text` read):** Read `.prov` and `.idx` via `os.pread` to locate the target function by name or unique hash prefix; `os.pread` and decompress **only** that function's slice to understand and design the change.
2. **Verify (full-binary integrity pass):** Run full verification separately from lazy `inspect`/`unfold` (since full digest checks read `.text` and all `.ast` slices). Confirm all container sections are unique and have `(sh_flags & 0x2) == 0` outside `PT_LOAD`; verify `target_arch` matches `e_machine`; verify the Ed25519 signature (if `--pubkey` is provided) before frame decompression; recompute `alloc_sections_sha256` and `elf_runtime_sha256`; confirm `.ast` slices form a contiguous non-overlapping partition of valid single-frame `zstd` streams; recompute every slice hash and `merkle_root`; confirm `.idx` agrees with `.prov`; and optionally re-check `.proof`.
3. **Patch & Rebuild (in the binary's native language):** Authenticate the input binary first, unpack the remaining slices into a confined temporary directory only at compile time, substitute the edited function (and updated proof if applicable), compile a clean binary with a local fixed toolchain invocation (never executing untrusted arbitrary commands from metadata), recompute runtime digests on the new binary, compress each slice independently (`zstd -12`), emit fresh `.idx`/`.ast`/`.prov` (and optional `.proof`/`.sem`), attach via `objcopy --add-section ... --set-section-flags ...=contents,readonly`, `chmod +x`, and re-verify.

---

> **Reference Prototype Note:** The experimental Python tools in this repository (`karyon.py`, `kterm/ksc.py`, `rust_demo/`, `rattle_demo/`, and `chromatin_scale/`) namespace ELF64 sections under `.karyon.{idx,ast,prov,proof,sem}` and use binary magic tags `KIDX`, `KAST`, and `KSEM` (alongside language-profile format tags) for compatibility with the repository's benchmark artifacts and recorded demos.
