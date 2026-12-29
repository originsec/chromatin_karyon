# Self-Carrying Chromatin Container Specification (Formats 2.1 – 2.3)

A **self-carrying chromatin container** embeds a compact, seekable semantic interface index, independently compressed per-function source slices, optional formal proof slices, and a runtime-plane integrity digest directly inside a compiled binary, using **non-loadable** (non-mapped) auxiliary storage so the OS/VM loader incurs **zero added PT_LOAD segment bytes**.

## 1. Format-Agnostic Logical Model (Three Mandatory + Two Optional Sections)
Every chromatin container carries three mandatory logical sections plus two optional sections:

- `karyon.idx` (JSON or binary `KIDX` v2/v3) — Seekable interface index: format version, language, module name, Merkle root(s), item order, optional preamble slice pointer, and per-item signatures, types, effects/contracts, 256-bit content hashes, and exact `(ast_offset, ast_zstd_len)` byte slices.
- `karyon.ast` (raw bytes) — Concatenation of independently compressed **single-frame Zstandard (`zstd`)** UTF-8 source slices (optional preamble slice + one slice per function; optionally prefixed with a `KAST` trained dictionary header in Format 2.3). Independent framing allows lazy unfolding of one function without decompressing siblings.
- `karyon.prov` (JSON) — Provenance & runtime-plane integrity metadata: format, language, module, Merkle root(s), runtime-plane SHA-256 digest(s), target architecture, compiler version/flags, embedded byte counts, `snapshot_uri`, and optional Ed25519 publisher signature.
- `karyon.proof` (raw bytes, optional) — Concatenation of independently compressed single-frame `zstd` companion proof modules (e.g., `.antt` modules).
- `karyon.sem` (raw bytes, optional) — Non-authoritative, regeneratable semantic routing cache (`KSEM`, excluded from publisher Ed25519 signing).

### Container Format Bindings
- **ELF64 (Linux/BSD — native reference implementation):** Sections `.karyon.idx`, `.karyon.ast`, `.karyon.prov`, and optional `.karyon.proof` / `.karyon.sem` with `SHF_ALLOC` (0x2) **unset** (`sh_addr = 0`, outside `PT_LOAD`). Added via `objcopy --add-section <sec>=<file> --set-section-flags <sec>=contents,readonly`.
- **PE/COFF (Windows — proposed binding):** Non-mapped `IMAGE_DIRECTORY_ENTRY_DEBUG` entries (`AddressOfRawData = 0`, non-zero `PointerToRawData`) or a structured non-mapped trailing overlay outside `SizeOfImage`.
- **Mach-O (macOS/iOS — proposed binding):** Non-mapped `LC_NOTE` load commands (`data_owner[16]` set to `"karyon.idx"`, `"karyon.ast"`, `"karyon.prov"`, etc., with `(offset, size)`; ignored by `dyld`, covered by `codesign`).
- **WebAssembly (Browser/WASI — browser simulation profile `2.0-wasm`):** Custom Sections (`section id = 0`) named `karyon.idx`, `karyon.ast`, `karyon.prov` (ignored by guest linear memory at instantiation per Wasm spec).

## 2. ELF64 Wire Specification (Formats `2.1`, `2.1-rust`, `2.1-rattle`)

### A. Unbuffered Lazy Access (`inspect` & `unfold`)
Open the binary unbuffered (`open(path, "rb", buffering=0)`) and use `os.pread(fd, size, offset)` so `.text` and unread slices are never read into memory:
1. Read the 64-byte ELF64 header: verify magic `\x7fELF`, class `2` (64-bit), little-endian `1`. Extract `e_machine` (`<H` at 18), `e_shoff` (`<Q` at 40), `e_shentsize` (`<H` at 58), `e_shnum` (`<H` at 60), `e_shstrndx` (`<H` at 62).
2. Read the section header table (`e_shnum * e_shentsize` bytes at `e_shoff`). Each 64-byte `Elf64_Shdr` unpacks as `<IIQQQQIIQQ`: `(sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize)`.
3. Read `.shstrtab` (header `e_shstrndx`) to resolve null-terminated section names.
4. **Inspect:** `pread` only `.karyon.prov` and `.karyon.idx` (never `.text` or `.karyon.ast`).
5. **Lazy Unfold:** Locate the target function entry in `.karyon.idx`, issue one `pread(fd, ast_zstd_len, ast_sh.sh_offset + ast_offset)`, and decompress that exact single `zstd` frame (`compression.zstd` in Python 3.14+ or `zstd -d`).

### B. Exact Runtime-Plane Digest (`alloc_sections_sha256`)
Compute SHA-256 over every ELF64 section in **section-table order** (`idx_i = 0, 1, ...`) where `(sh_flags & 0x2) != 0` (`SHF_ALLOC`):
```text
for idx_i, sec in enumerate(section_table):
  if (sec.sh_flags & 0x2) != 0:
    sha256.update(pack("<I", idx_i))
    sha256.update(sec.name.encode("utf-8") + b"\x00")
    sha256.update(pack("<IQQ", sec.sh_type, sec.sh_addr, sec.sh_size))
    sha256.update(b"" if sec.sh_type == 8 else pread(fd, sec.sh_size, sec.sh_offset))  # 8 = SHT_NOBITS (.bss)
```

### C. `.karyon.idx` & `.karyon.prov` Schemas (`2.1-rust` / `2.1` / `2.1-rattle`)
- **`.karyon.idx` (`2.1-rust`):**
  ```json
  {
    "format": "2.1-rust", "language": "rust", "module": "<name>", "merkle_root": "<64-hex>",
    "preamble_slice": {"ast_offset": 0, "ast_zstd_len": 12},
    "order": ["fn1", "fn2"],
    "functions": [{
      "name": "fn1", "hash": "<64-hex>", "signature": "fn fn1(...) -> ...",
      "params": "...", "ret": "...", "unsafe": false, "inferred_effects": [],
      "ast_offset": 12, "ast_zstd_len": 51
    }]
  }
  ```
  - **Rust function hash:** `sha256(norm(fn_src))` where `norm(s)` strips `//...` line comments, trims each line, drops blank lines, collapses internal whitespace runs to a single space, and joins with `\n`.
  - **Rust `merkle_root`:** `sha256(json_compact({"preamble_sha256": sha256(norm(preamble)), "functions": sorted([[name, hash], ...])}))` using `separators=(",", ":")`.
  - **Karyon `2.1`** omits `preamble_slice` and uses scope-safe alpha-normalized 256-bit SHA-256 function hashes (with Tarjan SCC cycle hashing) and `merkle_root = sha256("\n".join(f"{name}:{hash}" for name, hash in sorted(...)))`.
  - **Rattle `2.1-rattle`** adds `"proof_merkle_root"` and `"proofs": [{"name": "Lib.antt", "hash": "<64-hex>", "proof_offset": 0, "proof_zstd_len": 310}]` referencing `.karyon.proof`.
  - **Compact Binary + Zstd `.karyon.idx` (`2.2-sys`, magic `KIDX`):** For larger modules where raw JSON indexes outgrow `.karyon.ast`, `.karyon.idx` may use the binary `KIDX` v2 encoding instead of JSON (auto-detected by `raw[:4] == b"KIDX"`): a 12-byte header (`<4sBBHI`: magic `b"KIDX"`, version `2`, flags `0x01` = single-frame `zstd -12` body, reserved `0`, `raw_body_len`) followed by a dense binary table using 1-byte type tags, 1-byte effect bitmasks, raw 32-byte binary SHA-256 hashes, `uleb128` varints, and integer-indexed static call-graph adjacency lists (`calls_fns`, `calls_externs`). This shrinks `.karyon.idx` by ~5.7× vs. equivalent JSON and enables call-graph-scoped inspection (`inspect --agent --scope <fn_or_hash> --depth <N>` and `--effect <pure|alloc|write|io|sys>`).
- **`.karyon.prov` (`2.1-rust`):**
  ```json
  {
    "format": "2.1-rust", "language": "rust", "module": "<name>", "merkle_root": "<64-hex>",
    "alloc_sections_sha256": "<64-hex>", "rustc": "<rustc --version>",
    "target_arch": "x86_64", "opt_flags": ["-C", "opt-level=3", "-C", "target-cpu=native"],
    "ast_embedded": true, "ast_raw_bytes": 420, "ast_zstd_bytes": 327,
    "snapshot_uri": "karyon+rust://merkle/<merkle_root>"
  }
  ```
  `target_arch` maps ELF `e_machine`: `62 -> "x86_64"`, `183 -> "aarch64"`, `243 -> "riscv64"`.

## 3. Agent Verification & Offline Binary-to-Binary Patch Protocol
To verify and patch a self-carrying binary with **zero external helper scripts**:
1. **Inspect & Lazy Unfold (zero `.text` read):** Read `.karyon.prov` and `.karyon.idx` via `os.pread` to locate the target function by name or unique hash prefix; `os.pread` + decompress **only** that function's slice to study and design the edit.
2. **Verify (full-binary integrity pass):** Note that full digest verification reads `.text` (for `alloc_sections_sha256`) and all `.karyon.ast` slices (for `merkle_root`), so run it as a separate step from lazy `inspect`/`unfold`. Confirm all `.karyon.*` sections are unique and have `(sh_flags & 0x2) == 0`; verify `target_arch` matches `e_machine`; recompute `alloc_sections_sha256`; verify `.karyon.ast` slices form a contiguous non-overlapping partition `[0 .. len(.karyon.ast))` of valid single-frame `zstd` streams; recompute every slice hash and `merkle_root`; confirm `.karyon.idx` matches `.karyon.prov`.
3. **Patch & Rebuild (in the binary's native language):** Unpack the remaining slices only at compile time, substitute the edited function (and updated proof if `2.1-rattle`), compile a clean binary with the native compiler declared in `.karyon.prov` (e.g., `rustc` with `opt_flags`), recompute `alloc_sections_sha256` on the new clean binary, compress each slice independently (`zstd` level 12), emit fresh `.karyon.idx`/`.karyon.ast`/`.karyon.prov` (and `.karyon.proof`), attach via `objcopy --add-section ... --set-section-flags ...=contents,readonly`, `chmod +x`, and re-verify.

## 4. Scaling & Authentication Extensions (Format `2.3-chromatin`, `chromatin_scale/`)
For larger executables (hundreds to tens of thousands of functions) and builder authentication, the same non-loadable container model supports four backward-compatible extensions:

1. **Dictionary-Folded Lossless `.karyon.ast` (`KAST` header):** Optional 12-byte header (`<4sBBHI`: `"KAST"`, version `1`, flags `0x01` = zstd-compressed dict, reserved `0`, `dict_zstd_len`) followed by a single-frame `zstd`-compressed trained dictionary (2–4 KB) and concatenated independent single-frame standard RFC 8878 `zstd` slices (skippable frames rejected). Commits whole-section `ast_sha256` plus per-function `raw_sha256` and `raw_len` in `.karyon.idx` separate from language semantic IDs.
2. **Sharded Binary Index `.karyon.idx` (`KIDX` v3):** 32-byte header (`<4sBBHIIIIII`: `"KIDX"`, version `3`, flags, `shard_size` default 64, `num_fns`, `num_externs`, `num_shards`, `dir_offset=32`, `fuse_offset`, `shards_offset`), compact zstd directory (with sorted shard `[min_name, max_name]` bounds, `hash_prefix_map`, and optional shard dictionary), two 12-bit 3-wise Binary Fuse Filters (`sym_fuse` for O(1) negative symbol rejection; `tag_fuse` for shard skipping on keyword queries), and independently compressed 64-function shards carrying forward/reverse call-graph IDs and model-agnostic `micro_tags`.
3. **Optional Regeneratable Semantic Cache (`.karyon.sem`, magic `KSEM`):** Non-loadable, explicitly **non-authoritative** fifth section storing packed 1-bit binary vectors (32 B/fn at 256-d) and optional 16 B/fn token-trigram AST MinHash signatures, bound to `idx_sha256` for staleness detection and excluded from publisher signing so `reindex-sem` can regenerate embeddings offline from `.karyon.ast` without touching `.text` or invalidating signatures.
4. **Complete Loader-Plane Digest & Optional Ed25519 Provenance Signature (`karyon.prov.sig.v2`):** Computes `elf_runtime_sha256` over the normalized ELF64 header (masking only `e_shoff`, `e_shnum`, `e_shstrndx`), the full Program Header Table, and all file-backed `PT_LOAD` segment bytes (asserting strict outside-`PT_LOAD` placement of every `.karyon.*` section). Publishers may attach an RFC 8032 Ed25519 `"signature"` object in `.karyon.prov` over the canonical core digest subset (`alloc_sections_sha256`, `elf_runtime_sha256`, `idx_sha256`, `ast_sha256`, `ast_dict_sha256`, `preamble_sha256`, `merkle_root`, `profile`, `language`, `module`, `target_arch`, `num_fns`, `ast_raw_bytes`, `format`), verified before frame decompression when `--pubkey` is supplied.
