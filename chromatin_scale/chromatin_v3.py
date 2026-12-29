#!/usr/bin/env python3
"""Scaled Self-Carrying Chromatin Container Engine (Format 2.3).

Unifies three language- and format-agnostic scaling & authentication mechanisms
on top of non-loadable executable storage:

1. Dictionary-Folded Lossless .karyon.ast (KAST):
   Optional trained zstd dictionary header followed by independently framed
   single-frame standard zstd slices (RFC 8878). Commits whole-section
   `ast_sha256` AND per-function raw canonical byte SHA-256 + length in the
   authenticated index, separate from language-level semantic content IDs.

2. Sharded Compressed Binary Index .karyon.idx (KIDX v3):
   64-function independently compressed shards + sorted shard directory +
   exact 12-bit 3-wise Binary Fuse Filters (`sym_fuse` for O(1) negative symbol
   rejection; `tag_fuse` for shard skipping on keyword queries) + build-time
   model-agnostic semantic micro-tags.

3. Optional Regeneratable Semantic Routing Cache .karyon.sem (KSEM):
   Explicitly non-authoritative and excluded from publisher Ed25519 signing so
   future models can regenerate embeddings directly from lossless .karyon.ast
   without invalidating the publisher's signature. Bound to `idx_sha256` to
   detect staleness.

4. Optional Ed25519 Provenance Signing & Complete Runtime-Plane Measurement:
   Measures all ELF64 execution header bytes, the full Program Header Table,
   and all file-backed PT_LOAD segment ranges (including inter-section gaps),
   verifies strict outside-PT_LOAD placement of every .karyon.* section, and
   optionally authenticates core digests with Ed25519 (`karyon.prov.sig.v2`).
"""

from __future__ import annotations

import base64
import bisect
import compression.zstd as zstd
import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np

from .binary_fuse import BinaryFuse12

# ---------------------------------------------------------------------------
# Constants, Wire Magic & Resource Budgets
# ---------------------------------------------------------------------------

KAST_MAGIC = b"KAST"
KAST_VERSION = 1
KAST_FLAG_DICT_ZSTD = 0x01

KIDX_MAGIC = b"KIDX"
KIDX_V3 = 3
KIDX_V3_HDR_SIZE = 32
KIDX_V3_FLAG_ZSTD_SHARDS = 0x01
KIDX_V3_FLAG_SHARD_DICT = 0x02
KIDX_V3_FLAG_SYM_FUSE = 0x04
KIDX_V3_FLAG_TAG_FUSE = 0x08
KIDX_V3_FLAG_HASH_MAP = 0x10
KIDX_V3_KNOWN_FLAGS = (
    KIDX_V3_FLAG_ZSTD_SHARDS
    | KIDX_V3_FLAG_SHARD_DICT
    | KIDX_V3_FLAG_SYM_FUSE
    | KIDX_V3_FLAG_TAG_FUSE
    | KIDX_V3_FLAG_HASH_MAP
)

KSEM_MAGIC = b"KSEM"
KSEM_VERSION = 1
KSEM_FLAG_MINHASH = 0x01
KSEM_QUANT_1BIT = 1

ZSTD_STANDARD_MAGIC = b"\x28\xb5\x2f\xfd"

DEFAULT_SHARD_SIZE = 64
DEFAULT_AST_DICT_SIZE = 2048
DEFAULT_SEM_DIM = 256
DEFAULT_MINHASH_K = 8  # 8 x uint16 = 16 B/fn

ELF_SHF_ALLOC = 0x2
ELF_SHT_NOBITS = 8
ELF_PT_LOAD = 1
ELF_MACHINES = {62: "x86_64", 183: "aarch64", 243: "riscv64"}
ALLOWED_CHROMATIN_SECTIONS = frozenset(
    {".karyon.prov", ".karyon.idx", ".karyon.ast", ".karyon.sem", ".karyon.proof"}
)

EFFECT_BITS = {"alloc": 1, "write": 2, "io": 4, "sys": 8}
KNOWN_EFFECT_MASK = 0x0F

# Strict safety ceilings against malformed / decompression-bomb inputs
MAX_PROV_BYTES = 1 * 1024 * 1024
MAX_DICT_RAW_BYTES = 1 * 1024 * 1024
MAX_DIR_RAW_BYTES = 32 * 1024 * 1024
MAX_FUSE_BLOCK_BYTES = 32 * 1024 * 1024
MAX_SHARD_RAW_BYTES = 8 * 1024 * 1024
MAX_SLICE_RAW_BYTES = 8 * 1024 * 1024
MAX_TOTAL_AST_RAW_BYTES = 256 * 1024 * 1024
MAX_SEM_BYTES = 128 * 1024 * 1024
MAX_SEM_DIM = 4096
MAX_FNS = 500_000
MAX_SHARD_CACHE = 256

SIGNED_PROV_FIELDS: tuple[str, ...] = (
    "alloc_sections_sha256",
    "ast_dict_sha256",
    "ast_raw_bytes",
    "ast_sha256",
    "elf_runtime_sha256",
    "format",
    "idx_sha256",
    "language",
    "merkle_root",
    "module",
    "num_fns",
    "preamble_sha256",
    "profile",
    "target_arch",
)
SIG_DOMAIN = "karyon.prov.sig.v2"

_POPCNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


class ChromatinError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Strict Canonical Varint, String & Bounded Single-Frame Zstd Primitives
# ---------------------------------------------------------------------------


def _put_uvar(buf: bytearray, n: int) -> None:
    if isinstance(n, bool) or not isinstance(n, int) or n < 0 or n >= (1 << 64):
        raise ValueError(f"Invalid uint64 uvarint: {n!r}")
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            buf.append(b | 0x80)
        else:
            buf.append(b)
            return


def _get_uvar(data: bytes, pos: int, max_val: int = (1 << 64) - 1) -> tuple[int, int]:
    """Decode strict minimal canonical ULEB128 <= max_val (rejects overlong encodings)."""
    shift = 0
    val = 0
    n = len(data)
    start = pos
    while True:
        if pos >= n:
            raise ChromatinError("E_VERIFY", "Truncated uvarint")
        b = data[pos]
        pos += 1
        # Enforce 64-bit limit (10th byte may only carry bit 0)
        if shift == 63 and b > 1:
            raise ChromatinError("E_VERIFY", "Overflow uint64 uvarint")
        # Reject non-minimal trailing zero byte on multi-byte encodings
        if pos - start > 1 and b == 0:
            raise ChromatinError("E_VERIFY", "Non-minimal uvarint encoding")
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            if val > max_val:
                raise ChromatinError("E_VERIFY", f"uvarint {val} exceeds bound {max_val}")
            return val, pos
        shift += 7
        if shift > 63:
            raise ChromatinError("E_VERIFY", "Overflow uvarint")


def _put_str(buf: bytearray, s: str) -> None:
    b = s.encode("utf-8")
    _put_uvar(buf, len(b))
    buf.extend(b)


def _get_str(data: bytes, pos: int, max_len: int = 1 << 20) -> tuple[str, int]:
    ln, pos = _get_uvar(data, pos, max_val=max_len)
    if pos + ln > len(data):
        raise ChromatinError("E_VERIFY", "Truncated UTF-8 string")
    try:
        return data[pos : pos + ln].decode("utf-8"), pos + ln
    except UnicodeDecodeError as exc:
        raise ChromatinError("E_VERIFY", f"Invalid UTF-8 string: {exc}") from exc


def _eff_to_mask(effs: Iterable[str]) -> int:
    m = 0
    for e in effs:
        if e not in EFFECT_BITS:
            raise ChromatinError("E_ENCODE", f"Unknown effect '{e}' (cannot drop silently)")
        m |= EFFECT_BITS[e]
    return m


def _mask_to_eff(m: int) -> list[str]:
    if m & ~KNOWN_EFFECT_MASK:
        raise ChromatinError("E_VERIFY", f"Unknown effect mask bits: 0x{m:02x}")
    return [e for e, bit in EFFECT_BITS.items() if m & bit]


def _zstd_compress_single(
    raw: bytes, level: int = 12, zdict: zstd.ZstdDict | None = None
) -> bytes:
    if zdict is not None:
        comp = zstd.ZstdCompressor(level=level, zstd_dict=zdict)
        return comp.compress(raw, zstd.ZstdCompressor.FLUSH_FRAME)
    return zstd.compress(raw, level=level)


def _zstd_decompress_single(
    frame: bytes,
    zdict: zstd.ZstdDict | None = None,
    max_output: int = MAX_SLICE_RAW_BYTES,
) -> bytes:
    """Strictly verify and decompress ONE standard RFC 8878 zstd frame with output cap.

    Rejects skippable frames, multi-frame streams, trailing bytes, and output bombs.
    """
    if len(frame) < 4 or frame[:4] != ZSTD_STANDARD_MAGIC:
        raise ChromatinError(
            "E_VERIFY", "Slice does not start with standard RFC 8878 zstd frame magic"
        )
    dec = (
        zstd.ZstdDecompressor(zstd_dict=zdict)
        if zdict is not None
        else zstd.ZstdDecompressor()
    )
    try:
        out = dec.decompress(frame, max_length=max_output + 1)
    except Exception as exc:
        raise ChromatinError("E_VERIFY", f"Invalid zstd frame: {exc}") from exc
    if len(out) > max_output:
        raise ChromatinError(
            "E_LIMIT", f"Decompressed frame exceeded safety limit ({max_output} B)"
        )
    if not dec.eof or dec.unused_data:
        raise ChromatinError(
            "E_VERIFY", "Slice is not a single exact zstd frame (trailing/multi-frame data)"
        )
    return out


# ---------------------------------------------------------------------------
# Unbuffered ELF64 Reader, Complete Runtime-Plane Measurement & Safe Packer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ElfSectionHeader:
    index: int
    name: str
    sh_type: int
    sh_flags: int
    sh_addr: int
    sh_offset: int
    sh_size: int


@dataclass(frozen=True)
class ElfProgramHeader:
    index: int
    p_type: int
    p_flags: int
    p_offset: int
    p_vaddr: int
    p_paddr: int
    p_filesz: int
    p_memsz: int
    p_align: int


def _file_size(fd: int) -> int:
    return os.fstat(fd).st_size


def _pread_exact(fd: int, offset: int, size: int, fsize: int | None = None) -> bytes:
    if offset < 0 or size < 0:
        raise ChromatinError("E_VERIFY", f"Invalid negative pread ({offset}, {size})")
    if fsize is None:
        fsize = _file_size(fd)
    if offset + size > fsize:
        raise ChromatinError(
            "E_VERIFY", f"Read range [{offset}, {offset + size}) exceeds file size {fsize}"
        )
    if size == 0:
        return b""
    chunks = bytearray()
    rem = size
    cur = offset
    while rem > 0:
        chunk = os.pread(fd, rem, cur)
        if not chunk:
            raise ChromatinError("E_VERIFY", f"Unexpected EOF at offset {cur}")
        chunks.extend(chunk)
        cur += len(chunk)
        rem -= len(chunk)
    return bytes(chunks)


def read_elf64_headers(
    fd: int,
) -> tuple[int, list[ElfSectionHeader], list[ElfProgramHeader], bytes]:
    """Unbuffered os.pread of ELF64 header, program headers, section table, and .shstrtab."""
    fsize = _file_size(fd)
    ehdr = _pread_exact(fd, 0, 64, fsize=fsize)
    if ehdr[:4] != b"\x7fELF" or ehdr[4] != 2 or ehdr[5] != 1 or ehdr[6] != 1:
        raise ChromatinError("E_VERIFY", "Not a little-endian ELF64 v1 binary")
    e_type = struct.unpack_from("<H", ehdr, 16)[0]
    e_machine = struct.unpack_from("<H", ehdr, 18)[0]
    e_version = struct.unpack_from("<I", ehdr, 20)[0]
    e_phoff = struct.unpack_from("<Q", ehdr, 32)[0]
    e_shoff = struct.unpack_from("<Q", ehdr, 40)[0]
    e_ehsize = struct.unpack_from("<H", ehdr, 52)[0]
    e_phentsize = struct.unpack_from("<H", ehdr, 54)[0]
    e_phnum = struct.unpack_from("<H", ehdr, 56)[0]
    e_shentsize = struct.unpack_from("<H", ehdr, 58)[0]
    e_shnum = struct.unpack_from("<H", ehdr, 60)[0]
    e_shstrndx = struct.unpack_from("<H", ehdr, 62)[0]

    if e_version != 1 or e_ehsize != 64:
        raise ChromatinError("E_VERIFY", "Unsupported ELF64 header version/size")
    if e_type not in (2, 3):  # ET_EXEC or ET_DYN (PIE/shared)
        raise ChromatinError("E_VERIFY", f"Unsupported ELF e_type={e_type} (expected ET_EXEC/ET_DYN)")
    if e_machine not in ELF_MACHINES:
        raise ChromatinError("E_VERIFY", f"Unsupported ELF e_machine={e_machine}")
    if e_shentsize != 64 or e_shnum == 0 or e_shnum >= 0xFF00 or e_shstrndx >= e_shnum:
        raise ChromatinError("E_VERIFY", "Invalid or extended-numbered ELF64 section header table")
    if e_phnum >= 0xFFFF or (e_phnum > 0 and e_phentsize != 56):
        raise ChromatinError("E_VERIFY", "Invalid ELF64 program header table")

    phdrs: list[ElfProgramHeader] = []
    if e_phnum > 0:
        raw_phdrs = _pread_exact(fd, e_phoff, e_phnum * 56, fsize=fsize)
        for i in range(e_phnum):
            p_type, p_flags, p_off, p_va, p_pa, p_fsz, p_msz, p_al = struct.unpack_from(
                "<IIQQQQQQ", raw_phdrs, i * 56
            )
            if p_fsz > p_msz and p_type == ELF_PT_LOAD:
                raise ChromatinError("E_VERIFY", f"PT_LOAD[{i}] p_filesz > p_memsz")
            if p_fsz > 0 and p_off + p_fsz > fsize:
                raise ChromatinError("E_VERIFY", f"Program header [{i}] exceeds file size")
            phdrs.append(
                ElfProgramHeader(i, p_type, p_flags, p_off, p_va, p_pa, p_fsz, p_msz, p_al)
            )

    raw_shdrs = _pread_exact(fd, e_shoff, e_shnum * 64, fsize=fsize)
    parsed = [
        struct.unpack_from("<IIQQQQIIQQ", raw_shdrs, i * 64) for i in range(e_shnum)
    ]
    shstr = parsed[e_shstrndx]
    shstrtab = _pread_exact(fd, shstr[4], shstr[5], fsize=fsize)

    sections: list[ElfSectionHeader] = []
    for idx, rec in enumerate(parsed):
        name_off = rec[0]
        if name_off >= len(shstrtab):
            raise ChromatinError("E_VERIFY", f"Section [{idx}] name offset out of .shstrtab bounds")
        end = shstrtab.find(b"\x00", name_off)
        if end == -1:
            raise ChromatinError("E_VERIFY", f"Section [{idx}] missing NUL terminator in .shstrtab")
        try:
            name = shstrtab[name_off:end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ChromatinError("E_VERIFY", f"Invalid UTF-8 section name: {exc}") from exc
        if rec[1] != ELF_SHT_NOBITS and rec[5] > 0 and rec[4] + rec[5] > fsize:
            raise ChromatinError("E_VERIFY", f"Section '{name}' exceeds file size")
        sections.append(
            ElfSectionHeader(
                index=idx,
                name=name,
                sh_type=rec[1],
                sh_flags=rec[2],
                sh_addr=rec[3],
                sh_offset=rec[4],
                sh_size=rec[5],
            )
        )
    return e_machine, sections, phdrs, ehdr


def compute_elf_runtime_sha256(
    fd: int, ehdr: bytes, phdrs: list[ElfProgramHeader]
) -> str:
    """Complete loader-plane SHA-256 over ELF header, ALL program headers, and ALL PT_LOAD bytes.

    To remain invariant across non-ALLOC section attachment/reindexing (which
    updates section-header table pointers only), masks ONLY the three section-
    table pointer fields in bytes [40:48] (e_shoff) and [60:64] (e_shnum,
    e_shstrndx) when measuring both the 64-byte ELF header and any PT_LOAD
    segment overlapping byte offset 0. Covers 100% of ALL program headers
    (including PT_GNU_PROPERTY, PT_INTERP, PT_DYNAMIC, PT_TLS, PT_GNU_RELRO)
    and 100% of file-backed PT_LOAD segment bytes including inter-section gaps.
    """
    fsize = _file_size(fd)
    h = hashlib.sha256()
    h.update(b"karyon.elf.runtime.v1\x00")

    # 1. Normalized 64-byte ELF header (zeroes only e_shoff [40:48] and e_shnum/e_shstrndx [60:64])
    norm_ehdr = bytearray(ehdr)
    norm_ehdr[40:48] = b"\x00" * 8
    norm_ehdr[60:64] = b"\x00" * 4
    h.update(norm_ehdr)

    # 2. Complete ordered Program Header Table (every entry, zero skipped types!)
    h.update(struct.pack("<I", len(phdrs)))
    for ph in phdrs:
        h.update(
            struct.pack(
                "<IIIQQQQQQ",
                ph.index,
                ph.p_type,
                ph.p_flags,
                ph.p_offset,
                ph.p_vaddr,
                ph.p_paddr,
                ph.p_filesz,
                ph.p_memsz,
                ph.p_align,
            )
        )

    # 3. Every file-backed PT_LOAD segment byte range (including inter-section padding/gaps)
    for ph in phdrs:
        if ph.p_type == ELF_PT_LOAD and ph.p_filesz > 0:
            h.update(struct.pack("<IQQ", ph.index, ph.p_offset, ph.p_filesz))
            seg_bytes = bytearray(_pread_exact(fd, ph.p_offset, ph.p_filesz, fsize=fsize))
            # If this PT_LOAD maps the ELF header at file offset 0, apply the exact same mask
            if ph.p_offset < 64:
                for abs_pos in list(range(40, 48)) + list(range(60, 64)):
                    rel = abs_pos - ph.p_offset
                    if 0 <= rel < len(seg_bytes):
                        seg_bytes[rel] = 0
            h.update(seg_bytes)
    return h.hexdigest()


def compute_alloc_sections_sha256(fd: int, sections: list[ElfSectionHeader]) -> str:
    """Section-level SHA-256 digest over all SHF_ALLOC sections (backward diagnostic)."""
    fsize = _file_size(fd)
    h = hashlib.sha256()
    for sec in sections:
        if (sec.sh_flags & ELF_SHF_ALLOC) != 0:
            h.update(struct.pack("<I", sec.index))
            h.update(sec.name.encode("utf-8") + b"\x00")
            h.update(struct.pack("<IQQ", sec.sh_type, sec.sh_addr, sec.sh_size))
            if sec.sh_type != ELF_SHT_NOBITS:
                h.update(_pread_exact(fd, sec.sh_offset, sec.sh_size, fsize=fsize))
    return h.hexdigest()


def _sections_by_unique_name(
    sections: list[ElfSectionHeader],
    required: Iterable[str],
    phdrs: list[ElfProgramHeader] | None = None,
) -> dict[str, ElfSectionHeader]:
    """Validate allowlisted unique non-ALLOC .karyon.* sections strictly outside PT_LOAD."""
    by_name: dict[str, ElfSectionHeader] = {}
    for s in sections:
        if not s.name.startswith(".karyon."):
            continue
        if s.name not in ALLOWED_CHROMATIN_SECTIONS:
            raise ChromatinError("E_VERIFY", f"Disallowed/unknown chromatin section: {s.name}")
        if s.name in by_name:
            raise ChromatinError("E_VERIFY", f"Duplicate chromatin section: {s.name}")
        if (s.sh_flags & ELF_SHF_ALLOC) != 0 or s.sh_addr != 0:
            raise ChromatinError("E_VERIFY", f"Section {s.name} has SHF_ALLOC set or non-zero VA")
        if s.sh_type == ELF_SHT_NOBITS:
            raise ChromatinError("E_VERIFY", f"Section {s.name} is SHT_NOBITS (not file-backed)")
        by_name[s.name] = s

    # Verify strict outside-PT_LOAD placement and mutual disjointness
    if phdrs is not None:
        load_ranges = [
            (ph.p_offset, ph.p_offset + ph.p_filesz)
            for ph in phdrs
            if ph.p_type == ELF_PT_LOAD and ph.p_filesz > 0
        ]
        aux_ranges: list[tuple[int, int, str]] = []
        for name, s in by_name.items():
            s0, s1 = s.sh_offset, s.sh_offset + s.sh_size
            for l0, l1 in load_ranges:
                if s0 < l1 and l0 < s1:
                    raise ChromatinError(
                        "E_VERIFY",
                        f"Section {name} [{s0},{s1}) overlaps PT_LOAD [{l0},{l1})",
                    )
            aux_ranges.append((s0, s1, name))
        aux_ranges.sort()
        for i in range(1, len(aux_ranges)):
            if aux_ranges[i][0] < aux_ranges[i - 1][1]:
                raise ChromatinError(
                    "E_VERIFY",
                    f"Overlapping chromatin sections: {aux_ranges[i-1][2]} and {aux_ranges[i][2]}",
                )

    for req in required:
        if req not in by_name:
            raise ChromatinError("E_VERIFY", f"Missing required section: {req}")
    return by_name


def _run_objcopy_attach(
    src_elf: Path,
    dst_elf: Path,
    section_payloads: dict[str, bytes],
) -> None:
    """Safely attach ONLY allowlisted sections using generated private temp filenames."""
    for name in section_payloads:
        if name not in ALLOWED_CHROMATIN_SECTIONS:
            raise ChromatinError("E_ENCODE", f"Refusing to attach non-allowlisted section: {name}")
    objcopy_bin = shutil.which("objcopy")
    if not objcopy_bin:
        raise ChromatinError("E_OBJCOPY", "GNU objcopy not found in PATH")

    with tempfile.TemporaryDirectory(prefix="chromatin_oc_") as td:
        td_path = Path(td)
        cmd = [objcopy_bin]
        for rem in sorted(ALLOWED_CHROMATIN_SECTIONS):
            cmd.extend(["--remove-section", rem])
        for idx, (sec_name, data) in enumerate(sorted(section_payloads.items())):
            # Generated safe temp filename — never derived from section string!
            f = td_path / f"sec_{idx}.bin"
            f.write_bytes(data)
            cmd.extend(
                [
                    "--add-section",
                    f"{sec_name}={f}",
                    "--set-section-flags",
                    f"{sec_name}=contents,readonly",
                ]
            )
        cmd.extend([str(src_elf.resolve()), str(dst_elf.resolve())])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ChromatinError("E_OBJCOPY", f"objcopy failed: {proc.stderr.strip()}")
        # Preserve execute/read/write bits while stripping setuid/setgid/sticky!
        safe_mode = stat.S_IMODE(os.stat(src_elf).st_mode) & 0o0777
        os.chmod(dst_elf, safe_mode)


def _atomic_publish(tmp_file: Path, out_path: Path) -> None:
    os.replace(tmp_file, out_path)


# ---------------------------------------------------------------------------
# Ed25519 Provenance Signing & Verification
# ---------------------------------------------------------------------------


def _prov_signing_payload(prov: dict[str, Any]) -> bytes:
    """Domain-separated canonical JSON payload for Ed25519 signing.

    Requires every field in SIGNED_PROV_FIELDS to be explicitly present (never
    conflates absent vs null). Excludes regeneratable .karyon.sem metadata so
    offline reindex-sem preserves the original publisher's signature.
    """
    subset: dict[str, Any] = {}
    for k in SIGNED_PROV_FIELDS:
        if k not in prov:
            raise ChromatinError("E_SIG", f"Missing required signed provenance field: {k}")
        subset[k] = prov[k]
    return (SIG_DOMAIN + "\x00").encode("utf-8") + json.dumps(
        subset, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def generate_ed25519_keypair(priv_pem: Path, pub_pem: Path) -> str:
    """Create a new PEM Ed25519 keypair safely (exclusive 0600, no symlink follow)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if priv_pem.resolve() == pub_pem.resolve():
        raise ChromatinError("E_SIGN", "Private and public key paths must be distinct")

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    priv_bytes = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_bytes = pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        pfd = os.open(str(priv_pem), flags, 0o600)
        try:
            os.write(pfd, priv_bytes)
        finally:
            os.close(pfd)
    except OSError as exc:
        raise ChromatinError("E_SIGN", f"Failed creating private key exclusively: {exc}") from exc

    try:
        ufd = os.open(str(pub_pem), flags, 0o644)
        try:
            os.write(ufd, pub_bytes)
        finally:
            os.close(ufd)
    except OSError as exc:
        try:
            priv_pem.unlink(missing_ok=True)
        except OSError:
            pass
        raise ChromatinError("E_SIGN", f"Failed creating public key exclusively: {exc}") from exc

    raw_pub = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return hashlib.sha256(raw_pub).hexdigest()[:16]


def _sign_prov_dict(prov: dict[str, Any], priv_pem: Path) -> dict[str, Any]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    try:
        priv = serialization.load_pem_private_key(priv_pem.read_bytes(), password=None)
    except Exception as exc:
        raise ChromatinError("E_SIGN", f"Cannot load private key PEM: {exc}") from exc
    if not isinstance(priv, Ed25519PrivateKey):
        raise ChromatinError("E_SIGN", "Private key is not Ed25519")
    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    key_id = hashlib.sha256(raw_pub).hexdigest()[:16]
    sig = priv.sign(_prov_signing_payload(prov))
    return {
        "alg": "ed25519",
        "domain": SIG_DOMAIN,
        "key_id": key_id,
        "signed_fields": list(SIGNED_PROV_FIELDS),
        "sig_b64": base64.b64encode(sig).decode("ascii"),
    }


def _verify_prov_signature(prov: dict[str, Any], pub_pem: Path) -> str:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    sig_obj = prov.get("signature")
    if not isinstance(sig_obj, dict):
        raise ChromatinError("E_SIG", "Binary is unsigned (.karyon.prov has no signature)")
    if sig_obj.get("alg") != "ed25519" or sig_obj.get("domain") != SIG_DOMAIN:
        raise ChromatinError("E_SIG", f"Unsupported signature alg/domain: {sig_obj.get('alg')}")
    if sig_obj.get("signed_fields") != list(SIGNED_PROV_FIELDS):
        raise ChromatinError("E_SIG", "Signature signed_fields does not match required core fields")
    sig_b64 = sig_obj.get("sig_b64")
    if not isinstance(sig_b64, str):
        raise ChromatinError("E_SIG", "Malformed sig_b64 type")
    try:
        pub = serialization.load_pem_public_key(pub_pem.read_bytes())
    except Exception as exc:
        raise ChromatinError("E_SIG", f"Cannot load public key PEM: {exc}") from exc
    if not isinstance(pub, Ed25519PublicKey):
        raise ChromatinError("E_SIG", "Public key is not Ed25519")
    raw_pub = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    expected_kid = hashlib.sha256(raw_pub).hexdigest()[:16]
    if sig_obj.get("key_id") != expected_kid:
        raise ChromatinError(
            "E_SIG",
            f"Signature key_id mismatch: binary={sig_obj.get('key_id')} pubkey={expected_kid}",
        )
    try:
        sig_bytes = base64.b64decode(sig_b64, validate=True)
        if len(sig_bytes) != 64:
            raise ValueError("Ed25519 signature must be 64 bytes")
        pub.verify(sig_bytes, _prov_signing_payload(prov))
    except (InvalidSignature, ValueError) as exc:
        raise ChromatinError("E_SIG", f"Invalid Ed25519 provenance signature: {exc}") from exc
    return expected_kid


def _parse_prov_json(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_PROV_BYTES:
        raise ChromatinError("E_LIMIT", f".karyon.prov exceeds {MAX_PROV_BYTES} B cap")

    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        d: dict[str, Any] = {}
        for k, v in pairs:
            if k in d:
                raise ChromatinError("E_VERIFY", f"Duplicate JSON key in .karyon.prov: {k}")
            d[k] = v
        return d

    def _no_nan(tok: str) -> Any:
        raise ChromatinError("E_VERIFY", f"Non-finite JSON constant in .karyon.prov: {tok}")

    try:
        obj = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_dups,
            parse_constant=_no_nan,
        )
    except ChromatinError:
        raise
    except Exception as exc:
        raise ChromatinError("E_VERIFY", f"Invalid .karyon.prov JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ChromatinError("E_VERIFY", ".karyon.prov must be a JSON object")
    return obj


# ---------------------------------------------------------------------------
# 1. Dictionary-Folded Lossless .karyon.ast (KAST)
# ---------------------------------------------------------------------------


@dataclass
class KastEncoded:
    section_bytes: bytes
    ast_sha256: str
    used_dict: bool
    dict_raw_bytes: int
    dict_zstd_bytes: int
    dict_sha256: str | None
    preamble_slice: tuple[int, int] | None
    fn_slices: list[tuple[int, int]]
    raw_total_bytes: int
    plain_zstd_bytes: int


def encode_kast(
    fn_sources: list[bytes],
    preamble_source: bytes | None = None,
    use_dict: bool = True,
    dict_size: int = DEFAULT_AST_DICT_SIZE,
    level: int = 12,
) -> KastEncoded:
    """Encode per-function lossless UTF-8 slices with optional trained zstd dictionary."""
    # Enforce strict UTF-8 contract at pack time
    if preamble_source is not None:
        try:
            preamble_source.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ChromatinError("E_ENCODE", f"Preamble is not valid UTF-8: {exc}") from exc
    for i, s in enumerate(fn_sources):
        if len(s) == 0:
            raise ChromatinError("E_ENCODE", f"Empty function source at index {i}")
        try:
            s.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ChromatinError("E_ENCODE", f"Function [{i}] is not valid UTF-8: {exc}") from exc

    all_raw = ([preamble_source] if preamble_source is not None else []) + fn_sources
    raw_total = sum(len(b) for b in all_raw)
    plain_frames = [_zstd_compress_single(b, level=level) for b in all_raw]
    plain_total = sum(len(f) for f in plain_frames)

    chosen_dict_raw: bytes | None = None
    chosen_dict_zstd: bytes | None = None
    chosen_frames: list[bytes] = plain_frames

    if use_dict and len(fn_sources) >= 8 and raw_total >= dict_size * 2:
        try:
            if len(fn_sources) > 2000:
                step = max(1, len(fn_sources) // 2000)
                samples = fn_sources[::step][:2000]
            else:
                samples = fn_sources
            trained = zstd.train_dict(samples, dict_size=dict_size)
            raw_dict = trained.dict_content
            zdict = zstd.ZstdDict(raw_dict)
            dict_frame = _zstd_compress_single(raw_dict, level=level)
            dict_frames = [_zstd_compress_single(b, level=level, zdict=zdict) for b in all_raw]
            dict_total = 12 + len(dict_frame) + sum(len(f) for f in dict_frames)
            if dict_total < plain_total:
                chosen_dict_raw = raw_dict
                chosen_dict_zstd = dict_frame
                chosen_frames = dict_frames
        except (zstd.ZstdError, ValueError):
            pass

    out = bytearray()
    if chosen_dict_raw is not None and chosen_dict_zstd is not None:
        hdr = struct.pack(
            "<4sBBHI",
            KAST_MAGIC,
            KAST_VERSION,
            KAST_FLAG_DICT_ZSTD,
            0,
            len(chosen_dict_zstd),
        )
        out.extend(hdr)
        out.extend(chosen_dict_zstd)

    offsets: list[tuple[int, int]] = []
    for fr in chosen_frames:
        off = len(out)
        out.extend(fr)
        offsets.append((off, len(fr)))

    if preamble_source is not None:
        pre_slice: tuple[int, int] | None = offsets[0]
        fn_slices = offsets[1:]
    else:
        pre_slice = None
        fn_slices = offsets

    sec = bytes(out)
    return KastEncoded(
        section_bytes=sec,
        ast_sha256=hashlib.sha256(sec).hexdigest(),
        used_dict=chosen_dict_raw is not None,
        dict_raw_bytes=len(chosen_dict_raw) if chosen_dict_raw else 0,
        dict_zstd_bytes=len(chosen_dict_zstd) if chosen_dict_zstd else 0,
        dict_sha256=(
            hashlib.sha256(chosen_dict_raw).hexdigest() if chosen_dict_raw else None
        ),
        preamble_slice=pre_slice,
        fn_slices=fn_slices,
        raw_total_bytes=raw_total,
        plain_zstd_bytes=plain_total,
    )


def pread_kast_dict(
    fd: int, ast_sh: ElfSectionHeader
) -> tuple[zstd.ZstdDict | None, int, str | None, int]:
    """Read KAST dictionary header via minimal bounded os.pread."""
    if ast_sh.sh_size < 4:
        return None, 0, None, 0
    probe_len = min(12, ast_sh.sh_size)
    head = _pread_exact(fd, ast_sh.sh_offset, probe_len)
    if head[:4] != KAST_MAGIC:
        return None, 0, None, probe_len
    if len(head) < 12:
        raise ChromatinError("E_VERIFY", "Truncated KAST header")
    magic, ver, flags, resv, dict_zstd_len = struct.unpack("<4sBBHI", head)
    if magic != KAST_MAGIC or ver != KAST_VERSION or resv != 0 or flags not in (0, KAST_FLAG_DICT_ZSTD):
        raise ChromatinError("E_VERIFY", f"Invalid KAST header (ver={ver}, flags={flags}, resv={resv})")
    if dict_zstd_len == 0 or dict_zstd_len > MAX_DICT_RAW_BYTES or 12 + dict_zstd_len > ast_sh.sh_size:
        raise ChromatinError("E_VERIFY", "Invalid KAST dict_zstd_len")
    dict_payload = _pread_exact(fd, ast_sh.sh_offset + 12, dict_zstd_len)
    raw_dict = (
        _zstd_decompress_single(dict_payload, max_output=MAX_DICT_RAW_BYTES)
        if (flags & KAST_FLAG_DICT_ZSTD)
        else dict_payload
    )
    try:
        zdict = zstd.ZstdDict(raw_dict)
    except Exception as exc:
        raise ChromatinError("E_VERIFY", f"Invalid zstd dictionary payload: {exc}") from exc
    return (
        zdict,
        12 + dict_zstd_len,
        hashlib.sha256(raw_dict).hexdigest(),
        12 + dict_zstd_len,
    )


def pread_unfold_kast_slice(
    fd: int,
    ast_sh: ElfSectionHeader,
    ast_offset: int,
    ast_zstd_len: int,
    cached_dict: tuple[zstd.ZstdDict | None, int] | None = None,
    expected_raw_sha256: str | None = None,
    expected_raw_len: int | None = None,
) -> tuple[bytes, int]:
    """Lazily os.pread and decompress ONE verified UTF-8 function slice."""
    bytes_read = 0
    if cached_dict is None:
        zdict, data_start, _, hdr_bytes = pread_kast_dict(fd, ast_sh)
        bytes_read += hdr_bytes
    else:
        zdict, data_start = cached_dict
    if ast_zstd_len <= 0 or ast_offset < data_start or ast_offset + ast_zstd_len > ast_sh.sh_size:
        raise ChromatinError("E_VERIFY", "Slice range outside .karyon.ast data region")
    frame = _pread_exact(fd, ast_sh.sh_offset + ast_offset, ast_zstd_len)
    bytes_read += len(frame)
    cap = min(MAX_SLICE_RAW_BYTES, expected_raw_len) if expected_raw_len is not None else MAX_SLICE_RAW_BYTES
    raw = _zstd_decompress_single(frame, zdict=zdict, max_output=cap)
    if expected_raw_len is not None and len(raw) != expected_raw_len:
        raise ChromatinError(
            "E_VERIFY", f"Slice raw length mismatch: expected {expected_raw_len}, got {len(raw)}"
        )
    if expected_raw_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_raw_sha256:
        raise ChromatinError("E_VERIFY", "Slice raw_sha256 mismatch")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChromatinError("E_VERIFY", f"Decompressed slice is not valid UTF-8: {exc}") from exc
    return raw, bytes_read


# ---------------------------------------------------------------------------
# Deterministic Micro-Tag Extractor & Semantic / MinHash Engine
# ---------------------------------------------------------------------------

_STOP_TOKENS = frozenset({
    "fn", "let", "mut", "set", "if", "while", "for", "do", "ret", "pre", "post",
    "i64", "f64", "u8", "bool", "void", "buf_u8", "buf_f64", "buf_i64", "cstr",
    "true", "false", "res", "get", "put", "new_u8", "new_i64", "new_f64", "free",
    "i2f", "f2i", "i2u8", "u82i", "band", "bor", "bxor", "shl", "shr", "ashr", "bnot",
    "pub", "const", "return", "else", "match", "usize", "isize", "i32", "u32",
    "self", "val", "tmp", "idx", "len", "buf", "src", "dst", "ptr", "cnt", "out",
    "the", "and", "with", "from", "into", "that", "this",
})

_DOMAIN_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "bg": ("background", "color", "theme"),
    "fg": ("foreground", "color", "theme"),
    "rgb": ("color", "pixel", "rgb"),
    "ansi16": ("palette", "color", "ansi", "theme"),
    "xterm256": ("palette", "color", "256color"),
    "sgr": ("style", "color", "bold", "underline", "reverse", "ansi"),
    "csi": ("vt100", "escape", "ansi", "terminal", "dispatch"),
    "utf8": ("unicode", "decode", "utf8", "text"),
    "sb": ("scrollback", "history", "ring"),
    "scroll": ("scroll", "scrollback", "region"),
    "alt": ("alternate", "screen", "fullscreen", "1049"),
    "pty": ("terminal", "shell", "tty", "io"),
    "key": ("keyboard", "input", "xkb", "keysym"),
    "render": ("draw", "rasterize", "pixel", "framebuffer", "glyph"),
    "blend": ("alpha", "color", "pixel", "antialias"),
    "chan": ("channel", "pixel", "blend"),
    "dim": ("brightness", "darker", "color"),
    "cursor": ("cursor", "position", "row", "col"),
    "erase": ("clear", "delete", "blank"),
    "resize": ("geometry", "rows", "cols", "window"),
    "sieve": ("prime", "eratosthenes", "composite"),
    "prime": ("prime", "number", "math"),
    "mandel": ("fractal", "complex", "escape"),
    "matmul": ("matrix", "multiply", "linear", "algebra"),
    "tls": ("crypto", "certificate", "handshake", "security"),
    "cert": ("certificate", "x509", "expiry", "verify"),
    "http": ("network", "request", "response", "server"),
    "socket": ("network", "tcp", "io"),
    "hash": ("digest", "checksum", "crypto"),
    "parse": ("parser", "decode", "protocol"),
    "clamp": ("bounds", "range", "saturate"),
    "score": ("compute", "metric", "weight"),
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+")


def _split_identifier(tok: str) -> list[str]:
    """Split snake_case/camelCase while preserving compound keys like ansi16, utf8, 1049."""
    parts: list[str] = []
    for piece in tok.split("_"):
        if not piece:
            continue
        low_piece = piece.lower()
        if low_piece in _DOMAIN_EXPANSIONS:
            parts.append(low_piece)
            continue
        for sub in _CAMEL_RE.findall(piece):
            low = sub.lower()
            if len(low) >= 2:
                parts.append(low)
    return parts


def extract_micro_tags(
    name: str,
    canonical_src: str,
    effects: list[str],
    calls: list[str],
    max_tags: int = 10,
) -> list[str]:
    """Deterministically extract compact, lowercase, model-agnostic domain micro-tags."""
    weights: Counter[str] = Counter()
    for part in _split_identifier(name):
        if part not in _STOP_TOKENS:
            weights[part] += 6
        if part in _DOMAIN_EXPANSIONS:
            for syn in _DOMAIN_EXPANSIONS[part]:
                weights[syn] += 4
    for callee in calls:
        for part in _split_identifier(callee):
            if part not in _STOP_TOKENS:
                weights[part] += 2
            if part in _DOMAIN_EXPANSIONS:
                for syn in _DOMAIN_EXPANSIONS[part]:
                    weights[syn] += 1
    for e in effects:
        weights[e.lower()] += 2
    for tok in _TOKEN_RE.findall(canonical_src):
        for part in _split_identifier(tok):
            if part not in _STOP_TOKENS and len(part) >= 3:
                weights[part] += 1
    ranked = sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))
    return [t for t, _ in ranked[:max_tags]]


def _tokenize_for_sem(text: str) -> list[str]:
    out: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+", text):
        for part in _split_identifier(raw):
            if part not in _STOP_TOKENS:
                out.append(part)
                if part in _DOMAIN_EXPANSIONS:
                    out.extend(_DOMAIN_EXPANSIONS[part])
    return out


def simhash_embed_batch(
    docs: list[str], dim: int = DEFAULT_SEM_DIM
) -> np.ndarray:
    """Deterministic sublinear-TF 1-bit SimHash embedder (asymmetric-free, batch-invariant).

    Uses corpus-independent sublinear TF * character-specificity weights so
    single-query projections and streaming reindexing are 100% consistent.
    """
    if dim <= 0 or dim > MAX_SEM_DIM or dim % 8 != 0:
        raise ChromatinError("E_ENCODE", f"Invalid sem dim: {dim}")
    n_docs = len(docs)
    vec_bytes = dim // 8
    if n_docs == 0:
        return np.zeros((0, vec_bytes), dtype=np.uint8)

    proj_cache: dict[str, np.ndarray] = {}

    def _proj(term: str) -> np.ndarray:
        arr = proj_cache.get(term)
        if arr is not None:
            return arr
        raw = bytearray()
        ctr = 0
        while len(raw) < vec_bytes:
            raw.extend(hashlib.sha256(f"ksem:{term}:{ctr}".encode("utf-8")).digest())
            ctr += 1
        unpacked = np.unpackbits(np.frombuffer(bytes(raw[:vec_bytes]), dtype=np.uint8))[:dim]
        arr = unpacked.astype(np.float32) * 2.0 - 1.0
        proj_cache[term] = arr
        return arr

    packed = np.zeros((n_docs, vec_bytes), dtype=np.uint8)
    for i, doc in enumerate(docs):
        toks = _tokenize_for_sem(doc)
        if not toks:
            continue
        tf = Counter(toks)
        acc = np.zeros(dim, dtype=np.float32)
        for term, cnt in tf.items():
            w = (1.0 + math.log(cnt)) * (1.0 + 0.1 * min(len(term), 10))
            acc += w * _proj(term)
        packed[i] = np.packbits((acc >= 0.0).astype(np.uint8))
    return packed


def compute_ast_minhash(canonical_src: str, k: int = DEFAULT_MINHASH_K) -> np.ndarray:
    """Compute k x uint16 structural token-3-shingle MinHash (normalizing integer literals)."""
    raw_toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[()+\-*/<>=!&|%]+", canonical_src)
    # Normalize numeric literals so clones differing only in constants still match
    toks = ["<INT>" if t.isdigit() else t for t in raw_toks]
    if len(toks) < 3:
        shingles = {" ".join(toks)} if toks else {"<empty>"}
    else:
        shingles = {" ".join(toks[i : i + 3]) for i in range(len(toks) - 2)}

    sig = np.full(k, 0xFFFF, dtype=np.uint16)
    seeds_a = (
        0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9, 0x94D049BB133111EB, 0xD6E8FEB86659FD93,
        0xA5A3564E27F8862D, 0x517CC1B727220A95, 0x2545F4914F6CDD1D, 0x6C62272E07BB0142,
    )
    mask64 = (1 << 64) - 1
    for sh in shingles:
        sh_b = sh.encode("utf-8")
        for j in range(k):
            # Independent domain-separated SHA-256 per band for cleaner hash independence
            h = struct.unpack_from("<Q", hashlib.sha256(struct.pack("<I", j) + sh_b).digest(), 0)[0]
            v = (((h * seeds_a[j % len(seeds_a)]) & mask64) >> 48)
            if v < sig[j]:
                sig[j] = v
    return sig


# ---------------------------------------------------------------------------
# 2. Sharded Compressed Binary Index (KIDX v3) + 3-Wise Binary Fuse Filters
# ---------------------------------------------------------------------------


@dataclass
class KidxV3Header:
    version: int
    flags: int
    shard_size: int
    num_fns: int
    num_externs: int
    num_shards: int
    dir_offset: int
    fuse_offset: int
    shards_offset: int


@dataclass
class KidxV3Encoded:
    section_bytes: bytes
    idx_sha256: str
    num_shards: int
    dir_bytes: int
    sym_fuse_bytes: int
    tag_fuse_bytes: int
    shards_bytes: int
    used_shard_dict: bool
    sorted_fn_names: list[str]


def _encode_shard_body(fns: list[dict[str, Any]]) -> bytes:
    buf = bytearray()
    _put_uvar(buf, len(fns))
    for fn in fns:
        _put_uvar(buf, int(fn["fn_id"]))
        _put_uvar(buf, int(fn["decl_order"]))
        _put_str(buf, fn["name"])
        h_bytes = bytes.fromhex(fn["hash"])
        raw_h_bytes = bytes.fromhex(fn["raw_sha256"])
        if len(h_bytes) != 32 or len(raw_h_bytes) != 32:
            raise ChromatinError("E_ENCODE", f"Expected 32-byte hashes for {fn['name']}")
        buf.extend(h_bytes)
        buf.extend(raw_h_bytes)
        _put_uvar(buf, int(fn["raw_len"]))
        _put_str(buf, fn.get("signature", ""))
        _put_str(buf, fn.get("ret", ""))
        params = fn.get("params", [])
        _put_uvar(buf, len(params))
        for p in params:
            _put_str(buf, str(p[0]))
            _put_str(buf, str(p[1]))
        buf.append(_eff_to_mask(fn.get("effects", [])))
        pre = fn.get("pre", [])
        _put_uvar(buf, len(pre))
        for c in pre:
            _put_str(buf, c)
        post = fn.get("post", [])
        _put_uvar(buf, len(post))
        for c in post:
            _put_str(buf, c)
        _put_uvar(buf, int(fn["ast_offset"]))
        _put_uvar(buf, int(fn["ast_zstd_len"]))
        calls_ids = fn.get("calls_fn_ids", [])
        _put_uvar(buf, len(calls_ids))
        for cid in calls_ids:
            _put_uvar(buf, int(cid))
        callers_ids = fn.get("callers_fn_ids", [])
        _put_uvar(buf, len(callers_ids))
        for cid in callers_ids:
            _put_uvar(buf, int(cid))
        ext_ids = fn.get("calls_extern_ids", [])
        _put_uvar(buf, len(ext_ids))
        for eid in ext_ids:
            _put_uvar(buf, int(eid))
        tags = sorted({t.lower() for t in fn.get("micro_tags", []) if t})
        _put_uvar(buf, len(tags))
        for t in tags:
            _put_str(buf, t)
    return bytes(buf)


def _decode_shard_body(body: bytes, max_fns: int = MAX_FNS) -> list[dict[str, Any]]:
    pos = 0
    cnt, pos = _get_uvar(body, pos, max_val=max_fns)
    fns: list[dict[str, Any]] = []
    for _ in range(cnt):
        fn_id, pos = _get_uvar(body, pos, max_val=MAX_FNS)
        decl_order, pos = _get_uvar(body, pos, max_val=MAX_FNS)
        name, pos = _get_str(body, pos, max_len=4096)
        if pos + 64 > len(body):
            raise ChromatinError("E_VERIFY", "Truncated hashes in KIDX v3 shard")
        h_hex = body[pos : pos + 32].hex()
        raw_h_hex = body[pos + 32 : pos + 64].hex()
        pos += 64
        raw_len, pos = _get_uvar(body, pos, max_val=MAX_SLICE_RAW_BYTES)
        sig, pos = _get_str(body, pos, max_len=16384)
        ret, pos = _get_str(body, pos, max_len=1024)
        n_params, pos = _get_uvar(body, pos, max_val=256)
        params: list[list[str]] = []
        for _ in range(n_params):
            pn, pos = _get_str(body, pos, max_len=1024)
            pt, pos = _get_str(body, pos, max_len=1024)
            params.append([pn, pt])
        if pos >= len(body):
            raise ChromatinError("E_VERIFY", "Truncated effect mask in KIDX v3 shard")
        effs = _mask_to_eff(body[pos])
        pos += 1
        n_pre, pos = _get_uvar(body, pos, max_val=256)
        pre = []
        for _ in range(n_pre):
            c, pos = _get_str(body, pos, max_len=16384)
            pre.append(c)
        n_post, pos = _get_uvar(body, pos, max_val=256)
        post = []
        for _ in range(n_post):
            c, pos = _get_str(body, pos, max_len=16384)
            post.append(c)
        ast_off, pos = _get_uvar(body, pos, max_val=MAX_TOTAL_AST_RAW_BYTES)
        ast_len, pos = _get_uvar(body, pos, max_val=MAX_SLICE_RAW_BYTES)
        n_calls, pos = _get_uvar(body, pos, max_val=4096)
        calls_ids = []
        for _ in range(n_calls):
            cid, pos = _get_uvar(body, pos, max_val=MAX_FNS)
            calls_ids.append(cid)
        n_callers, pos = _get_uvar(body, pos, max_val=65536)
        callers_ids = []
        for _ in range(n_callers):
            cid, pos = _get_uvar(body, pos, max_val=MAX_FNS)
            callers_ids.append(cid)
        n_exts, pos = _get_uvar(body, pos, max_val=4096)
        ext_ids = []
        for _ in range(n_exts):
            eid, pos = _get_uvar(body, pos, max_val=65536)
            ext_ids.append(eid)
        n_tags, pos = _get_uvar(body, pos, max_val=64)
        tags = []
        for _ in range(n_tags):
            t, pos = _get_str(body, pos, max_len=256)
            tags.append(t)
        fns.append(
            {
                "fn_id": fn_id,
                "decl_order": decl_order,
                "name": name,
                "hash": h_hex,
                "raw_sha256": raw_h_hex,
                "raw_len": raw_len,
                "signature": sig,
                "params": params,
                "ret": ret,
                "effects": effs,
                "pre": pre,
                "post": post,
                "ast_offset": ast_off,
                "ast_zstd_len": ast_len,
                "calls_fn_ids": calls_ids,
                "callers_fn_ids": callers_ids,
                "calls_extern_ids": ext_ids,
                "micro_tags": tags,
            }
        )
    if pos != len(body):
        raise ChromatinError("E_VERIFY", f"Trailing bytes in KIDX v3 shard ({len(body) - pos})")
    return fns


def encode_kidx_v3(
    module: str,
    language: str,
    merkle_root: str,
    functions: list[dict[str, Any]],
    externs: list[dict[str, Any]] | None = None,
    preamble_slice: tuple[int, int] | None = None,
    shard_size: int = DEFAULT_SHARD_SIZE,
    level: int = 12,
    use_shard_dict: bool = True,
) -> KidxV3Encoded:
    """Encode sharded KIDX v3 index with 12-bit 3-wise Binary Fuse Filters & micro-tags."""
    if shard_size <= 0 or shard_size > 65535:
        raise ChromatinError("E_ENCODE", f"Invalid shard_size: {shard_size}")
    externs = externs or []

    # Validate unique extern names
    ext_to_id: dict[str, int] = {}
    for i, e in enumerate(externs):
        if e["name"] in ext_to_id:
            raise ChromatinError("E_ENCODE", f"Duplicate extern name: {e['name']}")
        ext_to_id[e["name"]] = i

    indexed = []
    for decl_i, fn in enumerate(functions):
        rec = dict(fn)
        rec["decl_order"] = int(fn.get("decl_order", decl_i))
        rec["micro_tags"] = sorted({t.lower() for t in rec.get("micro_tags", []) if t})
        indexed.append(rec)
    indexed.sort(key=lambda r: r["name"])

    name_to_id: dict[str, int] = {}
    for fid, rec in enumerate(indexed):
        if rec["name"] in name_to_id:
            raise ChromatinError("E_ENCODE", f"Duplicate function name: {rec['name']}")
        name_to_id[rec["name"]] = fid
        rec["fn_id"] = fid

    # Populate global calls_fn_ids & callers_fn_ids strictly (reject unknown references!)
    callers_map: dict[int, list[int]] = {i: [] for i in range(len(indexed))}
    for fid, rec in enumerate(indexed):
        c_ids = []
        for c in rec.get("calls_fns", []):
            if c not in name_to_id:
                raise ChromatinError("E_ENCODE", f"Unresolved callee '{c}' in {rec['name']}")
            c_ids.append(name_to_id[c])
        rec["calls_fn_ids"] = sorted(set(c_ids))
        for target_id in rec["calls_fn_ids"]:
            callers_map[target_id].append(fid)
        e_ids = []
        for e in rec.get("calls_externs", []):
            if e not in ext_to_id:
                raise ChromatinError("E_ENCODE", f"Unresolved extern '{e}' in {rec['name']}")
            e_ids.append(ext_to_id[e])
        rec["calls_extern_ids"] = sorted(set(e_ids))
    for fid, rec in enumerate(indexed):
        rec["callers_fn_ids"] = sorted(set(callers_map[fid]))

    num_fns = len(indexed)
    num_shards = (num_fns + shard_size - 1) // shard_size if num_fns > 0 else 0
    raw_shards: list[bytes] = []
    shard_bounds: list[tuple[str, str, int]] = []
    tag_shard_keys: list[bytes] = []
    for sid in range(num_shards):
        chunk = indexed[sid * shard_size : (sid + 1) * shard_size]
        raw_shards.append(_encode_shard_body(chunk))
        shard_bounds.append((chunk[0]["name"], chunk[-1]["name"], len(chunk)))
        seen_tags: set[str] = set()
        for rec in chunk:
            for t in rec["micro_tags"]:
                seen_tags.add(t)
        for t in sorted(seen_tags):
            tag_shard_keys.append(f"{t}\x00{sid}".encode("utf-8"))

    shard_dict_raw: bytes | None = None
    plain_comp_shards = [_zstd_compress_single(b, level=level) for b in raw_shards]
    comp_shards = plain_comp_shards
    if use_shard_dict and num_shards >= 8 and sum(len(b) for b in raw_shards) >= 8192:
        try:
            step = max(1, num_shards // 512)
            samples = raw_shards[::step][:512]
            trained = zstd.train_dict(samples, dict_size=2048)
            cand_raw = trained.dict_content
            cand_zdict = zstd.ZstdDict(cand_raw)
            cand_comp = [
                _zstd_compress_single(b, level=level, zdict=cand_zdict)
                for b in raw_shards
            ]
            if len(cand_raw) + sum(len(c) for c in cand_comp) < sum(
                len(c) for c in plain_comp_shards
            ):
                shard_dict_raw = cand_raw
                comp_shards = cand_comp
        except (zstd.ZstdError, ValueError):
            pass

    sym_fuse_bytes = BinaryFuse12.build([rec["name"] for rec in indexed]).to_bytes()
    tag_fuse_bytes = BinaryFuse12.build(tag_shard_keys).to_bytes()
    hash_pairs = sorted((int(rec["hash"][:8], 16), rec["fn_id"]) for rec in indexed)

    dir_raw = bytearray()
    _put_str(dir_raw, module)
    _put_str(dir_raw, language)
    m_bytes = bytes.fromhex(merkle_root)
    if len(m_bytes) != 32:
        raise ChromatinError("E_ENCODE", "merkle_root must be 64-char hex")
    dir_raw.extend(m_bytes)
    if preamble_slice is not None:
        dir_raw.append(1)
        _put_uvar(dir_raw, preamble_slice[0])
        _put_uvar(dir_raw, preamble_slice[1])
    else:
        dir_raw.append(0)

    _put_uvar(dir_raw, len(externs))
    for ext in externs:
        _put_str(dir_raw, ext["name"])
        _put_str(dir_raw, ext.get("c_symbol", ext.get("c_sym", "")))
        _put_str(dir_raw, ext.get("ret", ""))
        params = ext.get("params", [])
        _put_uvar(dir_raw, len(params))
        for p in params:
            _put_str(dir_raw, str(p[0]))
            _put_str(dir_raw, str(p[1]))
        dir_raw.append(_eff_to_mask(ext.get("effects", [])))

    _put_uvar(dir_raw, num_shards)
    rel_off = 0
    for sid in range(num_shards):
        min_n, max_n, cnt = shard_bounds[sid]
        clen = len(comp_shards[sid])
        rlen = len(raw_shards[sid])
        _put_str(dir_raw, min_n)
        _put_str(dir_raw, max_n)
        _put_uvar(dir_raw, cnt)
        _put_uvar(dir_raw, rel_off)
        _put_uvar(dir_raw, clen)
        _put_uvar(dir_raw, rlen)
        rel_off += clen

    _put_uvar(dir_raw, len(hash_pairs))
    for hp, fid in hash_pairs:
        dir_raw.extend(struct.pack("<II", hp, fid))

    if shard_dict_raw is not None:
        _put_uvar(dir_raw, len(shard_dict_raw))
        dir_raw.extend(shard_dict_raw)
    else:
        _put_uvar(dir_raw, 0)

    dir_zstd = _zstd_compress_single(bytes(dir_raw), level=level)

    flags = (
        KIDX_V3_FLAG_ZSTD_SHARDS
        | KIDX_V3_FLAG_SYM_FUSE
        | KIDX_V3_FLAG_TAG_FUSE
        | KIDX_V3_FLAG_HASH_MAP
    )
    if shard_dict_raw is not None:
        flags |= KIDX_V3_FLAG_SHARD_DICT

    fuse_block = (
        struct.pack("<II", len(sym_fuse_bytes), len(tag_fuse_bytes))
        + sym_fuse_bytes
        + tag_fuse_bytes
    )

    dir_offset = KIDX_V3_HDR_SIZE
    fuse_offset = dir_offset + len(dir_zstd)
    shards_offset = fuse_offset + len(fuse_block)

    hdr = struct.pack(
        "<4sBBHIIIIII",
        KIDX_MAGIC,
        KIDX_V3,
        flags,
        shard_size,
        num_fns,
        len(externs),
        num_shards,
        dir_offset,
        fuse_offset,
        shards_offset,
    )
    shards_concat = b"".join(comp_shards)
    full = hdr + dir_zstd + fuse_block + shards_concat

    return KidxV3Encoded(
        section_bytes=full,
        idx_sha256=hashlib.sha256(full).hexdigest(),
        num_shards=num_shards,
        dir_bytes=len(dir_zstd),
        sym_fuse_bytes=len(sym_fuse_bytes),
        tag_fuse_bytes=len(tag_fuse_bytes),
        shards_bytes=len(shards_concat),
        used_shard_dict=shard_dict_raw is not None,
        sorted_fn_names=[r["name"] for r in indexed],
    )


class KidxV3Reader:
    """Bounded, lazy unbuffered os.pread reader for sharded KIDX v3 sections."""

    def __init__(self, fd: int, idx_sh: ElfSectionHeader):
        self.fd = fd
        self.idx_sh = idx_sh
        self.bytes_read = 0
        self.shards_decompressed = 0
        self._shard_cache: dict[int, list[dict[str, Any]]] = {}

        if idx_sh.sh_size < KIDX_V3_HDR_SIZE:
            raise ChromatinError("E_VERIFY", "Truncated KIDX v3 header")
        raw_hdr = _pread_exact(fd, idx_sh.sh_offset, KIDX_V3_HDR_SIZE)
        self.bytes_read += KIDX_V3_HDR_SIZE
        (
            magic,
            ver,
            flags,
            shard_size,
            num_fns,
            num_externs,
            num_shards,
            dir_offset,
            fuse_offset,
            shards_offset,
        ) = struct.unpack("<4sBBHIIIIII", raw_hdr)
        if magic != KIDX_MAGIC or ver != KIDX_V3:
            raise ChromatinError("E_VERIFY", f"Not a KIDX v3 section (magic={magic!r}, ver={ver})")
        if flags & ~KIDX_V3_KNOWN_FLAGS:
            raise ChromatinError("E_VERIFY", f"Unsupported KIDX v3 flags: 0x{flags:02x}")
        if shard_size == 0 or num_fns > MAX_FNS:
            raise ChromatinError("E_VERIFY", "Invalid KIDX v3 shard_size or num_fns")
        expected_shards = (num_fns + shard_size - 1) // shard_size if num_fns > 0 else 0
        if num_shards != expected_shards:
            raise ChromatinError(
                "E_VERIFY",
                f"KIDX v3 num_shards mismatch: expected {expected_shards}, got {num_shards}",
            )
        if dir_offset != KIDX_V3_HDR_SIZE or not (
            dir_offset <= fuse_offset <= shards_offset <= idx_sh.sh_size
        ):
            raise ChromatinError("E_VERIFY", "Invalid KIDX v3 section offsets")

        self.header = KidxV3Header(
            version=ver,
            flags=flags,
            shard_size=shard_size,
            num_fns=num_fns,
            num_externs=num_externs,
            num_shards=num_shards,
            dir_offset=dir_offset,
            fuse_offset=fuse_offset,
            shards_offset=shards_offset,
        )

        dir_len = fuse_offset - dir_offset
        if dir_len > MAX_DIR_RAW_BYTES:
            raise ChromatinError("E_LIMIT", "KIDX v3 directory exceeds safety cap")
        dir_zstd = _pread_exact(fd, idx_sh.sh_offset + dir_offset, dir_len)
        self.bytes_read += len(dir_zstd)
        dir_raw = _zstd_decompress_single(dir_zstd, max_output=MAX_DIR_RAW_BYTES)
        self._parse_dir(dir_raw)

        fuse_len = shards_offset - fuse_offset
        if fuse_len > MAX_FUSE_BLOCK_BYTES or fuse_len < 8:
            raise ChromatinError("E_VERIFY", "Invalid KIDX v3 fuse block size")
        fuse_raw = _pread_exact(fd, idx_sh.sh_offset + fuse_offset, fuse_len)
        self.bytes_read += len(fuse_raw)
        sf_len, tf_len = struct.unpack_from("<II", fuse_raw, 0)
        if 8 + sf_len + tf_len != len(fuse_raw):
            raise ChromatinError("E_VERIFY", "KIDX v3 fuse block length mismatch")
        try:
            self.sym_fuse = BinaryFuse12.from_bytes(fuse_raw[8 : 8 + sf_len])
            self.tag_fuse = BinaryFuse12.from_bytes(
                fuse_raw[8 + sf_len : 8 + sf_len + tf_len]
            )
        except ValueError as exc:
            raise ChromatinError("E_VERIFY", f"Malformed BinaryFuse12: {exc}") from exc

    def _parse_dir(self, data: bytes) -> None:
        pos = 0
        self.module, pos = _get_str(data, pos, max_len=4096)
        self.language, pos = _get_str(data, pos, max_len=256)
        if pos + 32 > len(data):
            raise ChromatinError("E_VERIFY", "Truncated merkle_root in KIDX v3 dir")
        self.merkle_root = data[pos : pos + 32].hex()
        pos += 32
        if pos >= len(data):
            raise ChromatinError("E_VERIFY", "Truncated preamble flag in KIDX v3 dir")
        has_pre = data[pos]
        pos += 1
        if has_pre == 1:
            po, pos = _get_uvar(data, pos, max_val=MAX_TOTAL_AST_RAW_BYTES)
            pl, pos = _get_uvar(data, pos, max_val=MAX_SLICE_RAW_BYTES)
            self.preamble_slice: tuple[int, int] | None = (po, pl)
        elif has_pre == 0:
            self.preamble_slice = None
        else:
            raise ChromatinError("E_VERIFY", "Invalid preamble flag in KIDX v3 dir")

        n_ext, pos = _get_uvar(data, pos, max_val=65536)
        if n_ext != self.header.num_externs:
            raise ChromatinError("E_VERIFY", "Extern count mismatch in KIDX v3 dir")
        self.externs: list[dict[str, Any]] = []
        seen_ext: set[str] = set()
        for _ in range(n_ext):
            en, pos = _get_str(data, pos, max_len=4096)
            if en in seen_ext:
                raise ChromatinError("E_VERIFY", f"Duplicate extern '{en}' in KIDX v3 dir")
            seen_ext.add(en)
            cs, pos = _get_str(data, pos, max_len=4096)
            er, pos = _get_str(data, pos, max_len=1024)
            np_, pos = _get_uvar(data, pos, max_val=256)
            ps = []
            for _ in range(np_):
                pn, pos = _get_str(data, pos, max_len=1024)
                pt, pos = _get_str(data, pos, max_len=1024)
                ps.append([pn, pt])
            if pos >= len(data):
                raise ChromatinError("E_VERIFY", "Truncated extern effect mask in KIDX v3 dir")
            ef = _mask_to_eff(data[pos])
            pos += 1
            self.externs.append(
                {"name": en, "c_symbol": cs, "params": ps, "ret": er, "effects": ef}
            )

        n_sh, pos = _get_uvar(data, pos, max_val=MAX_FNS)
        if n_sh != self.header.num_shards:
            raise ChromatinError("E_VERIFY", "Shard count mismatch in KIDX v3 dir")
        self.shards: list[dict[str, Any]] = []
        self._shard_max_names: list[str] = []
        expected_rel = 0
        total_shard_fns = 0
        for sid in range(n_sh):
            min_n, pos = _get_str(data, pos, max_len=4096)
            max_n, pos = _get_str(data, pos, max_len=4096)
            cnt, pos = _get_uvar(data, pos, max_val=self.header.shard_size)
            roff, pos = _get_uvar(data, pos, max_val=self.idx_sh.sh_size)
            clen, pos = _get_uvar(data, pos, max_val=MAX_SHARD_RAW_BYTES)
            rlen, pos = _get_uvar(data, pos, max_val=MAX_SHARD_RAW_BYTES)
            expected_cnt = (
                self.header.shard_size
                if sid < n_sh - 1
                else self.header.num_fns - sid * self.header.shard_size
            )
            if cnt != expected_cnt or clen == 0 or rlen == 0:
                raise ChromatinError("E_VERIFY", f"Invalid shard [{sid}] occupancy/lengths")
            if roff != expected_rel:
                raise ChromatinError("E_VERIFY", f"Non-contiguous shard [{sid}] offset")
            if min_n > max_n or (sid > 0 and self._shard_max_names[-1] >= min_n):
                raise ChromatinError("E_VERIFY", f"Unordered shard [{sid}] name bounds")
            expected_rel += clen
            total_shard_fns += cnt
            self.shards.append(
                {
                    "shard_id": sid,
                    "min_name": min_n,
                    "max_name": max_n,
                    "count": cnt,
                    "rel_offset": roff,
                    "zstd_len": clen,
                    "raw_len": rlen,
                }
            )
            self._shard_max_names.append(max_n)
        if total_shard_fns != self.header.num_fns:
            raise ChromatinError("E_VERIFY", "Shard fn counts do not sum to num_fns")
        if self.header.shards_offset + expected_rel != self.idx_sh.sh_size:
            raise ChromatinError("E_VERIFY", "Shard payload partition does not end at .karyon.idx size")

        n_hp, pos = _get_uvar(data, pos, max_val=MAX_FNS)
        if n_hp != self.header.num_fns or pos + n_hp * 8 > len(data):
            raise ChromatinError("E_VERIFY", "Invalid hash_prefix_map length in KIDX v3 dir")
        self._hp_u32 = [0] * n_hp
        self._hp_fid = [0] * n_hp
        prev_pair = (-1, -1)
        for i in range(n_hp):
            hp, fid = struct.unpack_from("<II", data, pos + i * 8)
            if fid >= self.header.num_fns or (hp, fid) <= prev_pair:
                raise ChromatinError("E_VERIFY", "Invalid or unsorted hash_prefix_map entry")
            prev_pair = (hp, fid)
            self._hp_u32[i] = hp
            self._hp_fid[i] = fid
        pos += n_hp * 8

        sd_len, pos = _get_uvar(data, pos, max_val=MAX_DICT_RAW_BYTES)
        if pos + sd_len > len(data):
            raise ChromatinError("E_VERIFY", "Truncated shard dict in KIDX v3 dir")
        has_flag = bool(self.header.flags & KIDX_V3_FLAG_SHARD_DICT)
        if has_flag != (sd_len > 0):
            raise ChromatinError("E_VERIFY", "KIDX v3 shard dict flag/payload mismatch")
        self.shard_dict_raw = data[pos : pos + sd_len] if sd_len > 0 else None
        try:
            self.shard_zdict = (
                zstd.ZstdDict(self.shard_dict_raw) if self.shard_dict_raw else None
            )
        except Exception as exc:
            raise ChromatinError("E_VERIFY", f"Invalid KIDX v3 shard dict: {exc}") from exc
        pos += sd_len
        if pos != len(data):
            raise ChromatinError("E_VERIFY", "Trailing bytes in KIDX v3 directory")

    def read_shard(self, shard_id: int) -> list[dict[str, Any]]:
        """Lazily os.pread and decompress ONE 64-function shard (with bounded cache)."""
        cached = self._shard_cache.get(shard_id)
        if cached is not None:
            return cached
        if shard_id < 0 or shard_id >= len(self.shards):
            raise ChromatinError("E_VERIFY", f"Shard id out of range: {shard_id}")
        s = self.shards[shard_id]
        abs_off = self.idx_sh.sh_offset + self.header.shards_offset + s["rel_offset"]
        comp = _pread_exact(self.fd, abs_off, s["zstd_len"])
        self.bytes_read += len(comp)
        raw = (
            _zstd_decompress_single(comp, zdict=self.shard_zdict, max_output=s["raw_len"])
            if (self.header.flags & KIDX_V3_FLAG_ZSTD_SHARDS)
            else comp
        )
        if len(raw) != s["raw_len"]:
            raise ChromatinError("E_VERIFY", f"Shard {shard_id} raw length mismatch")
        fns = _decode_shard_body(raw, max_fns=s["count"])
        if len(fns) != s["count"]:
            raise ChromatinError("E_VERIFY", f"Shard {shard_id} fn count mismatch")
        if fns[0]["name"] != s["min_name"] or fns[-1]["name"] != s["max_name"]:
            raise ChromatinError("E_VERIFY", f"Shard {shard_id} name bounds mismatch")
        self.shards_decompressed += 1
        if len(self._shard_cache) >= MAX_SHARD_CACHE:
            # Simple FIFO eviction to keep reader RAM bounded
            self._shard_cache.pop(next(iter(self._shard_cache)))
        self._shard_cache[shard_id] = fns
        return fns

    def get_fn_by_id(self, fn_id: int) -> dict[str, Any]:
        if fn_id < 0 or fn_id >= self.header.num_fns:
            raise ChromatinError("E_NOT_FOUND", f"fn_id out of range: {fn_id}")
        sid = fn_id // self.header.shard_size
        local = fn_id % self.header.shard_size
        fns = self.read_shard(sid)
        if local >= len(fns) or fns[local]["fn_id"] != fn_id:
            raise ChromatinError("E_VERIFY", f"fn_id {fn_id} misplaced in shard {sid}")
        return fns[local]

    def lookup_name(self, name: str) -> dict[str, Any] | None:
        if not self.shards or not self.sym_fuse.contains(name):
            return None
        sid = bisect.bisect_left(self._shard_max_names, name)
        if sid >= len(self.shards) or name < self.shards[sid]["min_name"]:
            return None
        for fn in self.read_shard(sid):
            if fn["name"] == name:
                return fn
        return None

    def lookup_target(self, target: str) -> dict[str, Any]:
        exact = self.lookup_name(target)
        if exact is not None:
            return exact
        clean = target.lstrip("#").lower()
        if 4 <= len(clean) <= 64 and all(c in "0123456789abcdef" for c in clean):
            pad_lo = int((clean + "0" * 8)[:8], 16)
            pad_hi = int((clean + "f" * 8)[:8], 16)
            lo = bisect.bisect_left(self._hp_u32, pad_lo)
            hi = bisect.bisect_right(self._hp_u32, pad_hi)
            if hi - lo > 1024:
                raise ChromatinError("E_AMBIGUOUS", f"Hash prefix '{target}' too broad ({hi - lo} candidates)")
            matches = []
            for idx in range(lo, hi):
                fn = self.get_fn_by_id(self._hp_fid[idx])
                if fn["hash"].startswith(clean):
                    matches.append(fn)
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ChromatinError(
                    "E_AMBIGUOUS", f"Ambiguous hash prefix '{target}' matched {len(matches)} functions"
                )
        raise ChromatinError("E_NOT_FOUND", f"No function matching '{target}'")

    def candidate_shards_for_tags(self, query_terms: Iterable[str]) -> list[int]:
        terms = sorted({t.lower() for t in query_terms if t})
        if not terms:
            return []
        hits: set[int] = set()
        for t in terms:
            for sid in range(len(self.shards)):
                if self.tag_fuse.contains(f"{t}\x00{sid}".encode("utf-8")):
                    hits.add(sid)
        return sorted(hits)

    def scope_neighborhood(
        self, target: str, depth: int = 1
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if depth < 0 or depth > 16:
            raise ChromatinError("E_CLI", f"Invalid scope depth: {depth} (must be in [0, 16])")
        root = self.lookup_target(target)
        visited: dict[int, dict[str, Any]] = {root["fn_id"]: root}
        q: deque[tuple[int, int]] = deque([(root["fn_id"], 0)])
        while q:
            fid, d = q.popleft()
            if d >= depth:
                continue
            fn = visited[fid]
            for nid in fn["calls_fn_ids"] + fn["callers_fn_ids"]:
                if nid not in visited:
                    visited[nid] = self.get_fn_by_id(nid)
                    q.append((nid, d + 1))
        return root, sorted(visited.values(), key=lambda r: r["decl_order"])

    def load_all_functions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sid in range(len(self.shards)):
            out.extend(self.read_shard(sid))
        return out


# ---------------------------------------------------------------------------
# 3. Optional Regeneratable Semantic Routing Cache (.karyon.sem / KSEM)
# ---------------------------------------------------------------------------


@dataclass
class KsemSection:
    model_id: str
    bound_idx_sha256: str
    dim: int
    vec_bytes: int
    minhash_k: int
    num_fns: int
    payload_sha256: str
    vectors: np.ndarray
    minhash: np.ndarray | None


def encode_ksem(
    fn_docs: list[str],
    canonical_sources: list[str],
    bound_idx_sha256: str,
    model_id: str = "simhash-tf-v1",
    dim: int = DEFAULT_SEM_DIM,
    embed_fn: Callable[[list[str], int], np.ndarray] = simhash_embed_batch,
    include_minhash: bool = True,
    minhash_k: int = DEFAULT_MINHASH_K,
) -> tuple[bytes, str]:
    """Build non-authoritative, regeneratable .karyon.sem bound to idx_sha256."""
    if not model_id or len(model_id.encode("utf-8")) > 256:
        raise ChromatinError("E_ENCODE", "Invalid sem model_id")
    if dim <= 0 or dim > MAX_SEM_DIM or dim % 8 != 0:
        raise ChromatinError("E_ENCODE", f"Invalid sem dim: {dim}")
    idx_b = bytes.fromhex(bound_idx_sha256)
    if len(idx_b) != 32:
        raise ChromatinError("E_ENCODE", "bound_idx_sha256 must be 64-char hex")
    if len(fn_docs) != len(canonical_sources):
        raise ChromatinError("E_ENCODE", "fn_docs and canonical_sources length mismatch")
    num_fns = len(fn_docs)
    vecs = np.asarray(embed_fn(fn_docs, dim))
    vec_bytes = dim // 8
    if vecs.dtype != np.uint8 or vecs.shape != (num_fns, vec_bytes):
        raise ChromatinError(
            "E_ENCODE",
            f"Embedder must return uint8 shape {(num_fns, vec_bytes)}, got {vecs.dtype} {vecs.shape}",
        )
    vecs = np.ascontiguousarray(vecs)

    flags = KSEM_FLAG_MINHASH if include_minhash else 0
    mh_bytes = b""
    if include_minhash:
        if minhash_k < 2 or minhash_k > 64 or (minhash_k % 2) != 0:
            raise ChromatinError("E_ENCODE", f"minhash_k must be even in [2, 64], got {minhash_k}")
        mh = np.zeros((num_fns, minhash_k), dtype="<u2")
        for i, src in enumerate(canonical_sources):
            mh[i] = compute_ast_minhash(src, k=minhash_k)
        mh_bytes = mh.tobytes()
    else:
        minhash_k = 0

    payload = vecs.tobytes() + mh_bytes
    payload_digest = hashlib.sha256(payload).digest()
    mid_bytes = model_id.encode("utf-8")
    hdr = struct.pack(
        "<4sBBBBIHHHH",
        KSEM_MAGIC,
        KSEM_VERSION,
        flags,
        KSEM_QUANT_1BIT,
        0,
        num_fns,
        dim,
        vec_bytes,
        minhash_k,
        len(mid_bytes),
    )
    section = hdr + mid_bytes + idx_b + payload_digest + payload
    return section, hashlib.sha256(section).hexdigest()


def decode_ksem(raw: bytes) -> KsemSection:
    if len(raw) > MAX_SEM_BYTES or len(raw) < 20:
        raise ChromatinError("E_VERIFY", "Invalid or oversized KSEM section")
    (
        magic,
        ver,
        flags,
        quant,
        resv,
        num_fns,
        dim,
        vec_bytes,
        minhash_k,
        mid_len,
    ) = struct.unpack_from("<4sBBBBIHHHH", raw, 0)
    if (
        magic != KSEM_MAGIC
        or ver != KSEM_VERSION
        or resv != 0
        or quant != KSEM_QUANT_1BIT
        or (flags & ~KSEM_FLAG_MINHASH) != 0
    ):
        raise ChromatinError("E_VERIFY", f"Invalid KSEM header (magic={magic!r}, ver={ver})")
    if dim == 0 or dim > MAX_SEM_DIM or (dim % 8) != 0 or vec_bytes * 8 != dim:
        raise ChromatinError("E_VERIFY", f"Invalid KSEM dim/vec_bytes ({dim}/{vec_bytes})")
    if mid_len == 0 or mid_len > 256 or num_fns > MAX_FNS:
        raise ChromatinError("E_VERIFY", "Invalid KSEM model_id length or num_fns")
    has_mh = bool(flags & KSEM_FLAG_MINHASH)
    if has_mh and (minhash_k < 2 or minhash_k > 64 or (minhash_k % 2) != 0):
        raise ChromatinError("E_VERIFY", f"Invalid KSEM minhash_k={minhash_k}")
    if not has_mh and minhash_k != 0:
        raise ChromatinError("E_VERIFY", "Non-zero minhash_k without KSEM_FLAG_MINHASH")

    pos = 20
    if pos + mid_len + 64 > len(raw):
        raise ChromatinError("E_VERIFY", "Truncated KSEM header metadata")
    try:
        model_id = raw[pos : pos + mid_len].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChromatinError("E_VERIFY", f"Invalid UTF-8 model_id: {exc}") from exc
    pos += mid_len
    bound_idx = raw[pos : pos + 32].hex()
    pos += 32
    digest = raw[pos : pos + 32]
    pos += 32

    vec_nbytes = num_fns * vec_bytes
    mh_nbytes = (num_fns * minhash_k * 2) if has_mh else 0
    if pos + vec_nbytes + mh_nbytes != len(raw):
        raise ChromatinError("E_VERIFY", "KSEM payload length mismatch")
    payload = raw[pos:]
    if hashlib.sha256(payload).digest() != digest:
        raise ChromatinError("E_VERIFY", "KSEM payload SHA-256 mismatch")

    vectors = np.frombuffer(payload[:vec_nbytes], dtype=np.uint8).reshape((num_fns, vec_bytes))
    minhash = (
        np.frombuffer(payload[vec_nbytes:], dtype="<u2").reshape((num_fns, minhash_k))
        if mh_nbytes > 0
        else None
    )
    return KsemSection(
        model_id=model_id,
        bound_idx_sha256=bound_idx,
        dim=dim,
        vec_bytes=vec_bytes,
        minhash_k=minhash_k,
        num_fns=num_fns,
        payload_sha256=digest.hex(),
        vectors=vectors,
        minhash=minhash,
    )


def hamming_topk(
    vectors: np.ndarray, query_vec: np.ndarray, k: int = 50
) -> tuple[np.ndarray, np.ndarray]:
    if k <= 0:
        raise ChromatinError("E_CLI", f"k must be positive, got {k}")
    n = vectors.shape[0]
    if n == 0:
        return np.array([], dtype=np.int64), np.array([], dtype=np.int32)
    if query_vec.dtype != np.uint8 or query_vec.shape != (vectors.shape[1],):
        raise ChromatinError("E_CLI", "Query vector dtype/shape mismatch")
    k = min(k, n)
    xor = np.bitwise_xor(vectors, query_vec.reshape(1, -1))
    dists = _POPCNT_LUT[xor].sum(axis=1, dtype=np.int32)
    # Deterministic tie-breaking by ascending fn_id
    order = np.lexsort((np.arange(n, dtype=np.int64), dists))[:k]
    return order, dists[order]


def minhash_clones(
    minhash: np.ndarray,
    threshold: float = 0.625,
    max_pairs: int = 50,
    max_bucket: int = 64,
) -> dict[str, Any]:
    """Candidate near-duplicate detection via banded 16 B/fn MinHash LSH.

    Explicitly reports suppressed oversized clusters and truncation instead of
    silently dropping them.
    """
    if not (0.0 < threshold <= 1.0):
        raise ChromatinError("E_CLI", f"Invalid clone threshold: {threshold}")
    n, k = minhash.shape
    if n < 2 or k < 2:
        return {"pairs": [], "suppressed_clusters": 0, "truncated": False}
    bands = k // 2
    buckets: dict[tuple[int, int, int], list[int]] = {}
    for i in range(n):
        row = minhash[i]
        for b in range(bands):
            key = (b, int(row[2 * b]), int(row[2 * b + 1]))
            buckets.setdefault(key, []).append(i)

    seen: set[tuple[int, int]] = set()
    hits: list[tuple[int, int, float]] = []
    suppressed = 0
    truncated = False
    max_eval = max_pairs * 200

    for members in buckets.values():
        if len(members) < 2:
            continue
        if len(members) > max_bucket:
            suppressed += 1
            continue
        for a_i in range(len(members)):
            for b_i in range(a_i + 1, len(members)):
                if len(seen) >= max_eval:
                    truncated = True
                    break
                u, v = members[a_i], members[b_i]
                pair = (u, v) if u < v else (v, u)
                if pair in seen:
                    continue
                seen.add(pair)
                jac = float(np.mean(minhash[u] == minhash[v]))
                if jac >= threshold:
                    hits.append((u, v, jac))
            if truncated:
                break
    hits.sort(key=lambda x: (-x[2], x[0], x[1]))
    if len(hits) > max_pairs:
        truncated = True
        hits = hits[:max_pairs]
    return {"pairs": hits, "suppressed_clusters": suppressed, "truncated": truncated}


# ---------------------------------------------------------------------------
# 4. Language-Level Identity Verification & Canonical Merkle Root
# ---------------------------------------------------------------------------


def compute_merkle_root(
    module: str,
    language: str,
    profile: str,
    functions: list[dict[str, Any]],
    preamble_hash: str | None = None,
) -> str:
    """Length-unambiguous structured SHA-256 snapshot root over module identity."""
    payload = {
        "schema": "chromatin.root.v2",
        "profile": profile,
        "language": language,
        "module": module,
        "preamble_sha256": preamble_hash,
        "functions": sorted([fn["name"], fn["hash"], fn["raw_sha256"]] for fn in functions),
    }
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _verify_language_identity(
    profile: str,
    language: str,
    module_name: str,
    all_fns: list[dict[str, Any]],
    fn_sources_by_name: dict[str, bytes],
    preamble_bytes: bytes | None,
    externs: list[dict[str, Any]],
) -> bool:
    """Verify language-specific semantic hashes and metadata against reconstructed source."""
    if profile == "raw-bytes":
        for fn in all_fns:
            if fn["hash"] != fn["raw_sha256"]:
                raise ChromatinError(
                    "E_VERIFY",
                    f"raw-bytes profile hash mismatch for {fn['name']}: declared != raw_sha256",
                )
        return True

    if profile == "karyon" and language == "karyon":
        kterm_dir = Path(__file__).resolve().parent.parent / "kterm"
        if str(kterm_dir) not in sys.path:
            sys.path.insert(0, str(kterm_dir))
        import ksc

        decl_ordered = sorted(all_fns, key=lambda r: r["decl_order"])
        parts = [f"(mod {module_name}"]
        if preamble_bytes:
            parts.append(preamble_bytes.decode("utf-8"))
        for fn in decl_ordered:
            parts.append(fn_sources_by_name[fn["name"]].decode("utf-8"))
        parts.append(")")
        full_src = "\n".join(parts)
        try:
            mod = ksc.parse_module(full_src)
            ksc.check_module(mod)
            ksc.hash_module(mod)
        except Exception as exc:
            raise ChromatinError("E_VERIFY", f"Karyon language re-check failed: {exc}") from exc

        if len(mod.functions) != len(all_fns) or len(mod.externs) != len(externs):
            raise ChromatinError("E_VERIFY", "Reconstructed Karyon item count mismatch")

        by_fn = {f.name: f for f in mod.functions}
        id_to_name = {fn["fn_id"]: fn["name"] for fn in all_fns}
        eid_to_name = {i: e["name"] for i, e in enumerate(externs)}
        for fn in all_fns:
            kf = by_fn.get(fn["name"])
            if kf is None:
                raise ChromatinError("E_VERIFY", f"Missing reconstructed Karyon fn: {fn['name']}")
            if kf.hash_hex != fn["hash"]:
                raise ChromatinError(
                    "E_VERIFY", f"Karyon alpha-normalized hash mismatch for {fn['name']}"
                )
            if kf.canonical.encode("utf-8") != fn_sources_by_name[fn["name"]]:
                raise ChromatinError(
                    "E_VERIFY", f"Non-canonical Karyon source bytes for {fn['name']}"
                )
            if sorted(kf.effects) != sorted(fn["effects"]):
                raise ChromatinError("E_VERIFY", f"Effect mismatch for {fn['name']}")
            got_calls = sorted(id_to_name[c] for c in fn["calls_fn_ids"])
            if sorted(kf.calls_fns) != got_calls:
                raise ChromatinError("E_VERIFY", f"Call-graph mismatch for {fn['name']}")
            got_exts = sorted(eid_to_name[e] for e in fn["calls_extern_ids"])
            if sorted(kf.calls_externs) != got_exts:
                raise ChromatinError("E_VERIFY", f"Extern call mismatch for {fn['name']}")
        return True

    raise ChromatinError(
        "E_VERIFY", f"Unsupported verification profile='{profile}' for language='{language}'"
    )


# ---------------------------------------------------------------------------
# 5. Atomic High-Level ELF64 Operations (Pack / Sign / Search / Unfold / Reindex / Verify)
# ---------------------------------------------------------------------------


def pack_chromatin_v3_elf(
    base_elf: Path,
    out_elf: Path,
    module: str,
    language: str,
    functions: list[dict[str, Any]],
    fn_sources_by_name: dict[str, bytes],
    profile: str = "raw-bytes",
    externs: list[dict[str, Any]] | None = None,
    preamble_source: bytes | None = None,
    compiler_info: dict[str, Any] | None = None,
    shard_size: int = DEFAULT_SHARD_SIZE,
    use_ast_dict: bool = True,
    ast_dict_size: int = DEFAULT_AST_DICT_SIZE,
    include_sem: bool = True,
    sem_model_id: str = "simhash-tf-v1",
    sem_dim: int = DEFAULT_SEM_DIM,
    embed_fn: Callable[[list[str], int], np.ndarray] = simhash_embed_batch,
    level: int = 12,
    verify_output: bool = True,
) -> dict[str, Any]:
    """Transactionally pack and verify a Format 2.3 chromatin container into ELF64."""
    if profile not in ("raw-bytes", "karyon"):
        raise ChromatinError("E_ENCODE", f"Unsupported profile: {profile}")
    out_elf.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=str(out_elf.parent), prefix=".chromatin_pack_") as td:
        td_p = Path(td)
        # Snapshot immutable input & normalize once through objcopy so PT_GNU_PROPERTY
        # padding is canonical before computing elf_runtime_sha256
        snap_elf = td_p / "input_snap"
        shutil.copyfile(base_elf, snap_elf)
        os.chmod(snap_elf, stat.S_IMODE(os.stat(base_elf).st_mode) & 0o0777)

        norm_elf = td_p / "norm_elf"
        _run_objcopy_attach(snap_elf, norm_elf, {})

        with open(norm_elf, "rb", buffering=0) as fp:
            e_machine, secs, phdrs, ehdr = read_elf64_headers(fp.fileno())
            alloc_sha = compute_alloc_sections_sha256(fp.fileno(), secs)
            runtime_sha = compute_elf_runtime_sha256(fp.fileno(), ehdr, phdrs)
        target_arch = ELF_MACHINES[e_machine]

        # Canonical name-sorted function list with raw byte digests computed unconditionally
        sorted_fns: list[dict[str, Any]] = []
        for decl_i, fn in enumerate(functions):
            rec = dict(fn)
            rec["decl_order"] = int(fn.get("decl_order", decl_i))
            src_b = fn_sources_by_name[rec["name"]]
            rec["raw_sha256"] = hashlib.sha256(src_b).hexdigest()
            rec["raw_len"] = len(src_b)
            if profile == "raw-bytes":
                rec["hash"] = rec["raw_sha256"]
            sorted_fns.append(rec)
        sorted_fns.sort(key=lambda r: r["name"])
        ordered_sources = [fn_sources_by_name[r["name"]] for r in sorted_fns]

        for rec, src_b in zip(sorted_fns, ordered_sources):
            if not rec.get("micro_tags"):
                rec["micro_tags"] = extract_micro_tags(
                    rec["name"],
                    src_b.decode("utf-8"),
                    rec.get("effects", []),
                    rec.get("calls_fns", []),
                )
            else:
                rec["micro_tags"] = sorted({t.lower() for t in rec["micro_tags"] if t})

        kast = encode_kast(
            ordered_sources,
            preamble_source=preamble_source,
            use_dict=use_ast_dict,
            dict_size=ast_dict_size,
            level=level,
        )
        for rec, (off, clen) in zip(sorted_fns, kast.fn_slices):
            rec["ast_offset"] = off
            rec["ast_zstd_len"] = clen

        pre_hash = (
            hashlib.sha256(preamble_source).hexdigest()
            if preamble_source is not None
            else None
        )
        merkle_root = compute_merkle_root(
            module, language, profile, sorted_fns, preamble_hash=pre_hash
        )

        kidx = encode_kidx_v3(
            module=module,
            language=language,
            merkle_root=merkle_root,
            functions=sorted_fns,
            externs=externs,
            preamble_slice=kast.preamble_slice,
            shard_size=shard_size,
            level=level,
        )

        section_payloads: dict[str, bytes] = {
            ".karyon.idx": kidx.section_bytes,
            ".karyon.ast": kast.section_bytes,
        }
        sem_sha: str | None = None
        sem_bytes = 0
        if include_sem:
            fn_docs = [
                f"{rec['name']} {' '.join(rec['micro_tags'])} {src_b.decode('utf-8')}"
                for rec, src_b in zip(sorted_fns, ordered_sources)
            ]
            canon_strs = [s.decode("utf-8") for s in ordered_sources]
            sem_raw, sem_sha = encode_ksem(
                fn_docs=fn_docs,
                canonical_sources=canon_strs,
                bound_idx_sha256=kidx.idx_sha256,
                model_id=sem_model_id,
                dim=sem_dim,
                embed_fn=embed_fn,
                include_minhash=True,
            )
            section_payloads[".karyon.sem"] = sem_raw
            sem_bytes = len(sem_raw)

        prov: dict[str, Any] = {
            "format": "2.3-chromatin",
            "profile": profile,
            "language": language,
            "module": module,
            "merkle_root": merkle_root,
            "alloc_sections_sha256": alloc_sha,
            "elf_runtime_sha256": runtime_sha,
            "idx_sha256": kidx.idx_sha256,
            "ast_sha256": kast.ast_sha256,
            "target_arch": target_arch,
            "idx_encoding": "kidx-v3-sharded",
            "shard_size": shard_size,
            "num_fns": len(sorted_fns),
            "num_shards": kidx.num_shards,
            "ast_embedded": True,
            "ast_dict_used": kast.used_dict,
            "ast_dict_sha256": kast.dict_sha256,
            "ast_dict_zstd_bytes": kast.dict_zstd_bytes,
            "ast_raw_bytes": kast.raw_total_bytes,
            "ast_zstd_bytes": len(kast.section_bytes),
            "idx_bytes": len(kidx.section_bytes),
            "sem_embedded": include_sem,
            "sem_model_id": sem_model_id if include_sem else None,
            "sem_dim": sem_dim if include_sem else 0,
            "sem_bytes": sem_bytes,
            "sem_sha256": sem_sha,
            "preamble_sha256": pre_hash,
            "snapshot_uri": f"karyon+{language}://merkle/{merkle_root}",
        }
        if compiler_info:
            prov["compiler"] = compiler_info

        prov_bytes = json.dumps(prov, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
        section_payloads[".karyon.prov"] = prov_bytes

        tmp_out = td_p / "staged_out"
        _run_objcopy_attach(norm_elf, tmp_out, section_payloads)

        if verify_output:
            verify_chromatin_elf(tmp_out)

        _atomic_publish(tmp_out, out_elf)

    return {
        "output": str(out_elf),
        "profile": profile,
        "num_fns": len(sorted_fns),
        "num_shards": kidx.num_shards,
        "merkle_root": merkle_root,
        "alloc_sections_sha256": alloc_sha,
        "elf_runtime_sha256": runtime_sha,
        "idx_sha256": kidx.idx_sha256,
        "ast_sha256": kast.ast_sha256,
        "ast_dict_used": kast.used_dict,
        "ast_plain_zstd_bytes": kast.plain_zstd_bytes,
        "ast_section_bytes": len(kast.section_bytes),
        "ast_dict_zstd_bytes": kast.dict_zstd_bytes,
        "idx_bytes": len(kidx.section_bytes),
        "idx_dir_bytes": kidx.dir_bytes,
        "idx_sym_fuse_bytes": kidx.sym_fuse_bytes,
        "idx_tag_fuse_bytes": kidx.tag_fuse_bytes,
        "idx_shards_bytes": kidx.shards_bytes,
        "sem_bytes": sem_bytes,
        "prov_bytes": len(prov_bytes),
    }


def sign_chromatin_elf(
    bin_path: Path, priv_pem: Path, out_path: Path, force: bool = False
) -> dict[str, Any]:
    """Transactionally verify, Ed25519-sign core .karyon.prov digests, re-verify, and publish."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(out_path.parent), prefix=".chromatin_sign_") as td:
        td_p = Path(td)
        snap = td_p / "input_snap"
        shutil.copyfile(bin_path, snap)
        os.chmod(snap, stat.S_IMODE(os.stat(bin_path).st_mode) & 0o0777)

        # Strict full verification on immutable snapshot BEFORE signing
        verify_chromatin_elf(snap, strict_sem=False)

        with open(snap, "rb", buffering=0) as fp:
            fd = fp.fileno()
            _, secs, phdrs, _ = read_elf64_headers(fd)
            by_name = _sections_by_unique_name(
                secs, (".karyon.prov", ".karyon.idx", ".karyon.ast"), phdrs=phdrs
            )
            if ".karyon.proof" in by_name:
                raise ChromatinError(
                    "E_SIGN", ".karyon.proof signing requires a verified proof profile (unsupported here)"
                )
            prov = _parse_prov_json(
                _pread_exact(fd, by_name[".karyon.prov"].sh_offset, by_name[".karyon.prov"].sh_size)
            )
            if "signature" in prov and not force:
                raise ChromatinError("E_SIGN", "Binary is already signed (pass force=True to replace)")
            payloads = {
                name: _pread_exact(fd, sh.sh_offset, sh.sh_size)
                for name, sh in by_name.items()
                if name != ".karyon.prov"
            }

        sig_obj = _sign_prov_dict(prov, priv_pem)
        prov["signature"] = sig_obj
        payloads[".karyon.prov"] = json.dumps(
            prov, separators=(",", ":"), sort_keys=True, ensure_ascii=False
        ).encode("utf-8")

        tmp_out = td_p / "signed_out"
        _run_objcopy_attach(snap, tmp_out, payloads)

        # Derive matching pubkey and verify the newly written output BEFORE publishing!
        priv = serialization.load_pem_private_key(priv_pem.read_bytes(), password=None)
        assert isinstance(priv, Ed25519PrivateKey)
        tmp_pub = td_p / "check.pub.pem"
        tmp_pub.write_bytes(
            priv.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        ver = verify_chromatin_elf(tmp_out, pubkey_path=tmp_pub, strict_sem=False)
        assert ver["signature_status"] == "verified"

        _atomic_publish(tmp_out, out_path)

    return {
        "ok": True,
        "output": str(out_path),
        "alg": "ed25519",
        "domain": SIG_DOMAIN,
        "key_id": sig_obj["key_id"],
        "signed_fields": sig_obj["signed_fields"],
    }


def search_chromatin_elf(
    bin_path: Path,
    query: str,
    top_k: int = 5,
    stage1_k: int = 50,
    caller_model_id: str = "simhash-tf-v1",
    embed_fn: Callable[[list[str], int], np.ndarray] = simhash_embed_batch,
) -> dict[str, Any]:
    """Two-stage epigenetic routing search (reads ONLY metadata, KIDX shards & KSEM)."""
    if top_k <= 0 or top_k > 1000 or stage1_k <= 0 or stage1_k > 5000:
        raise ChromatinError("E_CLI", "Invalid top_k or stage1_k")
    q_terms = _tokenize_for_sem(query)
    q_term_set = set(q_terms)
    if not q_term_set:
        return {
            "query": query,
            "mode": "empty-query",
            "results": [],
            "shards_decompressed": 0,
            "idx_bytes_read": 0,
            "sem_bytes_read": 0,
        }

    with open(bin_path, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = read_elf64_headers(fd)
        by_name = _sections_by_unique_name(secs, (".karyon.prov", ".karyon.idx"), phdrs=phdrs)
        prov = _parse_prov_json(
            _pread_exact(fd, by_name[".karyon.prov"].sh_offset, by_name[".karyon.prov"].sh_size)
        )
        reader = KidxV3Reader(fd, by_name[".karyon.idx"])

        mode = "fallback-tag-fuse"
        sem_bytes_read = 0
        sem_vec_sims: dict[int, float] = {}

        if ".karyon.sem" in by_name:
            sem_sh = by_name[".karyon.sem"]
            # Check model_id in header BEFORE loading full vectors on mismatch!
            hdr_probe = _pread_exact(fd, sem_sh.sh_offset, min(320, sem_sh.sh_size))
            sem_bytes_read += len(hdr_probe)
            embedded_mid: str | None = None
            if len(hdr_probe) >= 20 and hdr_probe[:4] == KSEM_MAGIC:
                mid_len = struct.unpack_from("<H", hdr_probe, 18)[0]
                if 20 + mid_len <= len(hdr_probe):
                    try:
                        embedded_mid = hdr_probe[20 : 20 + mid_len].decode("utf-8")
                    except UnicodeDecodeError:
                        embedded_mid = None

            if embedded_mid == caller_model_id:
                try:
                    sem_raw = _pread_exact(fd, sem_sh.sh_offset, sem_sh.sh_size)
                    sem_bytes_read = len(sem_raw)
                    ksem = decode_ksem(sem_raw)
                    if ksem.num_fns == reader.header.num_fns and ksem.bound_idx_sha256 == prov.get("idx_sha256"):
                        mode = f"ksem-1bit+{caller_model_id}"
                        q_vec = embed_fn([query], ksem.dim)[0]
                        top_ids, dists = hamming_topk(ksem.vectors, q_vec, k=stage1_k)
                        for fid, d in zip(top_ids.tolist(), dists.tolist()):
                            sem_vec_sims[fid] = 1.0 - (float(d) / float(ksem.dim))
                    else:
                        mode = "fallback-stale-ksem"
                except ChromatinError:
                    mode = "fallback-corrupt-ksem"
            else:
                mode = f"fallback-model-mismatch(embedded={embedded_mid},caller={caller_model_id})"

        # Exact tag-filtered shard candidates (eliminates Binary Fuse false positives!)
        fuse_shards = reader.candidate_shards_for_tags(q_term_set)
        cand_ids: set[int] = set(sem_vec_sims.keys())
        for sid in fuse_shards:
            for fn in reader.read_shard(sid):
                # Require actual tag or name token hit rather than admitting whole shard blindly
                if (q_term_set & set(fn["micro_tags"])) or (
                    q_term_set & set(_split_identifier(fn["name"]))
                ):
                    cand_ids.add(fn["fn_id"])

        scored: list[tuple[float, float, float, dict[str, Any]]] = []
        for fid in cand_ids:
            fn = reader.get_fn_by_id(fid)
            name_toks = set(_split_identifier(fn["name"]))
            tag_toks = set(fn["micro_tags"])
            sig_toks = set(_tokenize_for_sem(fn.get("signature", "")))
            lex_score = (
                2.5 * len(q_term_set & name_toks)
                + 1.2 * len(q_term_set & tag_toks)
                + 0.4 * len(q_term_set & sig_toks)
            ) / float(len(q_term_set))
            vec_sim = sem_vec_sims.get(fid, 0.0)
            combined = lex_score + vec_sim
            if combined > 0.0:
                scored.append((combined, vec_sim, lex_score, fn))

        scored.sort(key=lambda item: (-item[0], item[3]["fn_id"]))
        results = [
            {
                "fn_id": fn["fn_id"],
                "name": fn["name"],
                "hash": fn["hash"][:12],
                "score": round(score, 4),
                "vec_sim": round(vs, 4),
                "lex_score": round(ls, 4),
                "effects": fn["effects"],
                "micro_tags": fn["micro_tags"],
                "ast_zstd_len": fn["ast_zstd_len"],
            }
            for score, vs, ls, fn in scored[:top_k]
        ]
        return {
            "query": query,
            "mode": mode,
            "module": reader.module,
            "total_fns": reader.header.num_fns,
            "total_shards": reader.header.num_shards,
            "shards_decompressed": reader.shards_decompressed,
            "idx_bytes_read": reader.bytes_read,
            "sem_bytes_read": sem_bytes_read,
            "results": results,
        }


def unfold_chromatin_elf(bin_path: Path, target: str) -> dict[str, Any]:
    """Unbuffered lazy unfold of ONE function with raw_sha256 + length verification."""
    with open(bin_path, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = read_elf64_headers(fd)
        by_name = _sections_by_unique_name(
            secs, (".karyon.prov", ".karyon.idx", ".karyon.ast"), phdrs=phdrs
        )
        reader = KidxV3Reader(fd, by_name[".karyon.idx"])
        fn = reader.lookup_target(target)
        ast_sh = by_name[".karyon.ast"]
        raw_src, ast_bytes_read = pread_unfold_kast_slice(
            fd,
            ast_sh,
            fn["ast_offset"],
            fn["ast_zstd_len"],
            expected_raw_sha256=fn["raw_sha256"],
            expected_raw_len=fn["raw_len"],
        )
        return {
            "name": fn["name"],
            "fn_id": fn["fn_id"],
            "hash": fn["hash"],
            "raw_sha256": fn["raw_sha256"],
            "shards_decompressed": reader.shards_decompressed,
            "total_shards": reader.header.num_shards,
            "idx_bytes_read": reader.bytes_read,
            "ast_bytes_read": ast_bytes_read,
            "ast_slice_zstd_len": fn["ast_zstd_len"],
            "total_ast_section_bytes": ast_sh.sh_size,
            "source": raw_src.decode("utf-8"),
        }


def reindex_sem_elf(
    bin_path: Path,
    out_path: Path,
    new_model_id: str,
    dim: int = DEFAULT_SEM_DIM,
    embed_fn: Callable[[list[str], int], np.ndarray] = simhash_embed_batch,
    pubkey_path: Path | None = None,
) -> dict[str, Any]:
    """Transactionally regenerate .karyon.sem from verified lossless .karyon.ast.

    Verifies the core independently of any missing/damaged old .karyon.sem,
    preserves .karyon.idx, .karyon.ast, runtime plane, and any publisher Ed25519
    signature bit-for-bit, and verifies the published output atomically.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(out_path.parent), prefix=".chromatin_reidx_") as td:
        td_p = Path(td)
        snap = td_p / "input_snap"
        shutil.copyfile(bin_path, snap)
        os.chmod(snap, stat.S_IMODE(os.stat(bin_path).st_mode) & 0o0777)

        # Verify core (tolerant of damaged/missing old optional .karyon.sem)
        in_ver = verify_chromatin_elf(snap, pubkey_path=pubkey_path, strict_sem=False)

        with open(snap, "rb", buffering=0) as fp:
            fd = fp.fileno()
            _, secs, phdrs, _ = read_elf64_headers(fd)
            by_name = _sections_by_unique_name(
                secs, (".karyon.prov", ".karyon.idx", ".karyon.ast"), phdrs=phdrs
            )
            prov = _parse_prov_json(
                _pread_exact(fd, by_name[".karyon.prov"].sh_offset, by_name[".karyon.prov"].sh_size)
            )
            idx_raw = _pread_exact(fd, by_name[".karyon.idx"].sh_offset, by_name[".karyon.idx"].sh_size)
            ast_sh = by_name[".karyon.ast"]
            ast_raw = _pread_exact(fd, ast_sh.sh_offset, ast_sh.sh_size)

            reader = KidxV3Reader(fd, by_name[".karyon.idx"])
            all_fns = reader.load_all_functions()
            zdict, data_start, _, _ = pread_kast_dict(fd, ast_sh)

            fn_docs: list[str] = []
            canon_strs: list[str] = []
            for fn in all_fns:
                src_b, _ = pread_unfold_kast_slice(
                    fd,
                    ast_sh,
                    fn["ast_offset"],
                    fn["ast_zstd_len"],
                    cached_dict=(zdict, data_start),
                    expected_raw_sha256=fn["raw_sha256"],
                    expected_raw_len=fn["raw_len"],
                )
                s = src_b.decode("utf-8")
                canon_strs.append(s)
                fn_docs.append(f"{fn['name']} {' '.join(fn['micro_tags'])} {s}")

        new_sem, new_sem_sha = encode_ksem(
            fn_docs=fn_docs,
            canonical_sources=canon_strs,
            bound_idx_sha256=prov["idx_sha256"],
            model_id=new_model_id,
            dim=dim,
            embed_fn=embed_fn,
            include_minhash=True,
        )
        prov["sem_embedded"] = True
        prov["sem_model_id"] = new_model_id
        prov["sem_dim"] = dim
        prov["sem_bytes"] = len(new_sem)
        prov["sem_sha256"] = new_sem_sha
        new_prov = json.dumps(
            prov, separators=(",", ":"), sort_keys=True, ensure_ascii=False
        ).encode("utf-8")

        payloads = {
            ".karyon.prov": new_prov,
            ".karyon.idx": idx_raw,
            ".karyon.ast": ast_raw,
            ".karyon.sem": new_sem,
        }
        tmp_out = td_p / "reindexed_out"
        _run_objcopy_attach(snap, tmp_out, payloads)

        out_ver = verify_chromatin_elf(tmp_out, pubkey_path=pubkey_path, strict_sem=True)
        if (
            out_ver["merkle_root"] != in_ver["merkle_root"]
            or out_ver["elf_runtime_sha256"] != in_ver["elf_runtime_sha256"]
            or out_ver["idx_sha256"] != in_ver["idx_sha256"]
            or out_ver["ast_sha256"] != in_ver["ast_sha256"]
        ):
            raise ChromatinError("E_VERIFY", "Post-reindex core digest mismatch")

        _atomic_publish(tmp_out, out_path)

    return {
        "ok": True,
        "output": str(out_path),
        "new_sem_model_id": new_model_id,
        "new_sem_bytes": len(new_sem),
        "new_sem_sha256": new_sem_sha,
        "merkle_root": out_ver["merkle_root"],
        "elf_runtime_sha256": out_ver["elf_runtime_sha256"],
        "signature_status": out_ver["signature_status"],
    }


def verify_chromatin_elf(
    bin_path: Path,
    pubkey_path: Path | None = None,
    strict_sem: bool = True,
) -> dict[str, Any]:
    """Full bounded cryptographic, structural, and language-level verification."""
    with open(bin_path, "rb", buffering=0) as fp:
        fd = fp.fileno()
        e_machine, secs, phdrs, ehdr = read_elf64_headers(fd)
        by_name = _sections_by_unique_name(
            secs, (".karyon.prov", ".karyon.idx", ".karyon.ast"), phdrs=phdrs
        )

        prov = _parse_prov_json(
            _pread_exact(fd, by_name[".karyon.prov"].sh_offset, by_name[".karyon.prov"].sh_size)
        )
        if prov.get("format") != "2.3-chromatin":
            raise ChromatinError("E_VERIFY", f"Unexpected format: {prov.get('format')}")
        profile = prov.get("profile")
        if profile not in ("raw-bytes", "karyon"):
            raise ChromatinError("E_VERIFY", f"Unsupported verification profile: {profile!r}")

        # 1. Authenticate bounded manifest FIRST when a trusted public key is supplied
        sig_status = "absent"
        sig_key_id: str | None = None
        if pubkey_path is not None:
            sig_key_id = _verify_prov_signature(prov, pubkey_path)
            sig_status = "verified"
        elif isinstance(prov.get("signature"), dict):
            sig_status = "present_unverified"
            kid = prov["signature"].get("key_id")
            sig_key_id = kid if isinstance(kid, str) else None

        # 2. Authenticate raw section digests BEFORE decompressing untrusted frames!
        idx_sh = by_name[".karyon.idx"]
        ast_sh = by_name[".karyon.ast"]
        if idx_sh.sh_size != prov.get("idx_bytes"):
            raise ChromatinError("E_VERIFY", "idx_bytes mismatch")
        if ast_sh.sh_size != prov.get("ast_zstd_bytes"):
            raise ChromatinError("E_VERIFY", "ast_zstd_bytes mismatch")

        idx_raw_bytes = _pread_exact(fd, idx_sh.sh_offset, idx_sh.sh_size)
        recomputed_idx_sha = hashlib.sha256(idx_raw_bytes).hexdigest()
        if recomputed_idx_sha != prov.get("idx_sha256"):
            raise ChromatinError("E_VERIFY", "idx_sha256 mismatch (.karyon.idx altered)")

        ast_raw_section = _pread_exact(fd, ast_sh.sh_offset, ast_sh.sh_size)
        recomputed_ast_sha = hashlib.sha256(ast_raw_section).hexdigest()
        if recomputed_ast_sha != prov.get("ast_sha256"):
            raise ChromatinError("E_VERIFY", "ast_sha256 mismatch (.karyon.ast altered)")

        # 3. Target architecture & complete ELF runtime-plane + SHF_ALLOC digests
        expected_arch = ELF_MACHINES[e_machine]
        if prov.get("target_arch") != expected_arch:
            raise ChromatinError(
                "E_VERIFY", f"target_arch mismatch: prov={prov.get('target_arch')} elf={expected_arch}"
            )
        recomputed_alloc = compute_alloc_sections_sha256(fd, secs)
        if recomputed_alloc != prov.get("alloc_sections_sha256"):
            raise ChromatinError("E_VERIFY", "alloc_sections_sha256 mismatch (runtime plane altered)")
        recomputed_runtime = compute_elf_runtime_sha256(fd, ehdr, phdrs)
        if recomputed_runtime != prov.get("elf_runtime_sha256"):
            raise ChromatinError("E_VERIFY", "elf_runtime_sha256 mismatch (ELF headers/PT_LOAD altered)")

        # 4. KIDX v3 structural, routing, graph symmetry, prefix-map & Binary Fuse checks
        reader = KidxV3Reader(fd, idx_sh)
        if (
            reader.module != prov.get("module")
            or reader.language != prov.get("language")
            or reader.header.num_fns != prov.get("num_fns")
            or reader.header.num_shards != prov.get("num_shards")
            or reader.header.shard_size != prov.get("shard_size")
        ):
            raise ChromatinError("E_VERIFY", "Metadata mismatch between .karyon.prov and .karyon.idx")

        all_fns = reader.load_all_functions()
        n_fns = len(all_fns)
        decl_orders: set[int] = set()
        expected_callers: dict[int, set[int]] = {i: set() for i in range(n_fns)}
        for i, fn in enumerate(all_fns):
            if fn["fn_id"] != i:
                raise ChromatinError("E_VERIFY", f"Non-contiguous fn_id at {i}")
            if i > 0 and all_fns[i - 1]["name"] >= fn["name"]:
                raise ChromatinError("E_VERIFY", "Functions not strictly sorted by name in KIDX v3")
            decl_orders.add(fn["decl_order"])
            if not reader.sym_fuse.contains(fn["name"]):
                raise ChromatinError("E_VERIFY", f"sym_fuse false negative for {fn['name']}")
            sid = i // reader.header.shard_size
            for t in fn["micro_tags"]:
                if not reader.tag_fuse.contains(f"{t}\x00{sid}".encode("utf-8")):
                    raise ChromatinError("E_VERIFY", f"tag_fuse false negative for ({t}, {sid})")
            # Check sorted unique call-graph edges & bounds
            c_ids = fn["calls_fn_ids"]
            if c_ids != sorted(set(c_ids)) or any(c >= n_fns for c in c_ids):
                raise ChromatinError("E_VERIFY", f"Invalid calls_fn_ids in {fn['name']}")
            for c in c_ids:
                expected_callers[c].add(i)
            e_ids = fn["calls_extern_ids"]
            if e_ids != sorted(set(e_ids)) or any(e >= reader.header.num_externs for e in e_ids):
                raise ChromatinError("E_VERIFY", f"Invalid calls_extern_ids in {fn['name']}")
        if decl_orders != set(range(n_fns)):
            raise ChromatinError("E_VERIFY", "decl_order is not a permutation of 0..num_fns-1")
        for i, fn in enumerate(all_fns):
            if fn["callers_fn_ids"] != sorted(expected_callers[i]):
                raise ChromatinError("E_VERIFY", f"Inverse callers_fn_ids mismatch for {fn['name']}")

        # Recompute & verify exact sorted hash_prefix_map
        expected_hp = sorted((int(fn["hash"][:8], 16), fn["fn_id"]) for fn in all_fns)
        got_hp = list(zip(reader._hp_u32, reader._hp_fid))
        if got_hp != expected_hp:
            raise ChromatinError("E_VERIFY", "hash_prefix_map does not match function hashes")

        # 5. KAST dictionary + preflight contiguous slice partition + per-slice raw_sha256 + UTF-8
        zdict, data_start, dict_sha, _ = pread_kast_dict(fd, ast_sh)
        if bool(prov.get("ast_dict_used")) != (zdict is not None):
            raise ChromatinError("E_VERIFY", "ast_dict_used mismatch")
        if zdict is not None and dict_sha != prov.get("ast_dict_sha256"):
            raise ChromatinError("E_VERIFY", "ast_dict_sha256 mismatch")

        # Preflight range contiguity BEFORE decompressing any slice!
        ranges: list[tuple[int, int, str]] = []
        if reader.preamble_slice is not None:
            ranges.append((reader.preamble_slice[0], reader.preamble_slice[1], "<preamble>"))
        for fn in all_fns:
            ranges.append((fn["ast_offset"], fn["ast_zstd_len"], fn["name"]))
        ranges.sort(key=lambda r: r[0])
        cursor = data_start
        for off, ln, label in ranges:
            if off != cursor or ln <= 0:
                raise ChromatinError(
                    "E_VERIFY", f"Non-contiguous slice at {label}: expected {cursor}, got {off}"
                )
            cursor += ln
        if cursor != ast_sh.sh_size:
            raise ChromatinError("E_VERIFY", ".karyon.ast has unclaimed trailing bytes")

        # Decompress & verify EVERY slice's exact raw_len, raw_sha256, and UTF-8!
        pre_raw: bytes | None = None
        pre_hash: str | None = None
        raw_sum = 0
        if reader.preamble_slice is not None:
            pre_raw, _ = pread_unfold_kast_slice(
                fd, ast_sh, reader.preamble_slice[0], reader.preamble_slice[1], cached_dict=(zdict, data_start)
            )
            pre_hash = hashlib.sha256(pre_raw).hexdigest()
            if pre_hash != prov.get("preamble_sha256"):
                raise ChromatinError("E_VERIFY", "preamble_sha256 mismatch")
            raw_sum += len(pre_raw)
        elif prov.get("preamble_sha256") is not None:
            raise ChromatinError("E_VERIFY", "prov declares preamble_sha256 without preamble_slice")

        fn_sources_by_name: dict[str, bytes] = {}
        for fn in all_fns:
            src_b, _ = pread_unfold_kast_slice(
                fd,
                ast_sh,
                fn["ast_offset"],
                fn["ast_zstd_len"],
                cached_dict=(zdict, data_start),
                expected_raw_sha256=fn["raw_sha256"],
                expected_raw_len=fn["raw_len"],
            )
            raw_sum += len(src_b)
            if raw_sum > MAX_TOTAL_AST_RAW_BYTES:
                raise ChromatinError("E_LIMIT", "Total decompressed AST exceeded safety cap")
            fn_sources_by_name[fn["name"]] = src_b

        if raw_sum != prov.get("ast_raw_bytes"):
            raise ChromatinError("E_VERIFY", "ast_raw_bytes mismatch")

        # 6. Language-level semantic identity verification & snapshot Merkle root
        lang_id_ok = _verify_language_identity(
            profile=profile,
            language=reader.language,
            module_name=reader.module,
            all_fns=all_fns,
            fn_sources_by_name=fn_sources_by_name,
            preamble_bytes=pre_raw,
            externs=reader.externs,
        )
        recomputed_merkle = compute_merkle_root(
            reader.module, reader.language, profile, all_fns, preamble_hash=pre_hash
        )
        if recomputed_merkle != prov.get("merkle_root") or recomputed_merkle != reader.merkle_root:
            raise ChromatinError("E_VERIFY", "merkle_root mismatch")

        # 7. Optional non-authoritative .karyon.sem cache status (distinct from core!)
        sem_status = "absent"
        sem_model: str | None = None
        if ".karyon.sem" in by_name:
            try:
                sem_sh = by_name[".karyon.sem"]
                sem_raw = _pread_exact(fd, sem_sh.sh_offset, sem_sh.sh_size)
                ksem = decode_ksem(sem_raw)
                if ksem.num_fns != n_fns:
                    raise ChromatinError("E_VERIFY", ".karyon.sem num_fns mismatch")
                if ksem.bound_idx_sha256 != recomputed_idx_sha:
                    raise ChromatinError("E_VERIFY", ".karyon.sem bound_idx_sha256 stale")
                if hashlib.sha256(sem_raw).hexdigest() != prov.get("sem_sha256"):
                    raise ChromatinError("E_VERIFY", ".karyon.sem SHA-256 mismatch")
                if ksem.model_id != prov.get("sem_model_id") or ksem.dim != prov.get("sem_dim"):
                    raise ChromatinError("E_VERIFY", ".karyon.sem metadata mismatch")
                sem_status = "verified"
                sem_model = ksem.model_id
            except ChromatinError:
                if strict_sem:
                    raise
                sem_status = "invalid_ignored"
        elif prov.get("sem_embedded"):
            if strict_sem:
                raise ChromatinError("E_VERIFY", "prov declares sem_embedded=true but .karyon.sem missing")
            sem_status = "missing_ignored"

        return {
            "ok": True,
            "format": prov["format"],
            "profile": profile,
            "module": reader.module,
            "num_fns": n_fns,
            "num_shards": reader.header.num_shards,
            "outside_pt_load_ok": True,
            "target_arch_ok": True,
            "alloc_sections_digest_ok": True,
            "elf_runtime_digest_ok": True,
            "idx_digest_ok": True,
            "ast_bytes_verified": True,
            "language_identity_verified": lang_id_ok,
            "ast_merkle_verified": True,
            "fuse_zero_fn_ok": True,
            "sem_status": sem_status,
            "sem_model_id": sem_model,
            "signature_status": sig_status,
            "signature_key_id": sig_key_id,
            "merkle_root": recomputed_merkle,
            "elf_runtime_sha256": recomputed_runtime,
            "idx_sha256": recomputed_idx_sha,
            "ast_sha256": recomputed_ast_sha,
        }


# ---------------------------------------------------------------------------
# CLI Entrypoint (Normalizes ALL Errors to Structured JSON)
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(
        description="Scaled Self-Carrying Chromatin Container CLI (Format 2.3)"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("verify", help="Verify Format 2.3 ELF64 chromatin binary")
    p_ver.add_argument("binary", type=Path)
    p_ver.add_argument("--pubkey", type=Path, default=None)
    p_ver.add_argument("--ignore-bad-sem", action="store_true")

    p_sig = sub.add_parser("sign", help="Sign core .karyon.prov digests with Ed25519")
    p_sig.add_argument("binary", type=Path)
    p_sig.add_argument("--privkey", type=Path, required=True)
    p_sig.add_argument("-o", "--output", type=Path, required=True)
    p_sig.add_argument("--force", action="store_true")

    p_kg = sub.add_parser("keygen", help="Generate an Ed25519 signing keypair (PEM)")
    p_kg.add_argument("--privkey", type=Path, required=True)
    p_kg.add_argument("--pubkey", type=Path, required=True)

    p_unf = sub.add_parser("unfold", help="Lazily unfold one verified function slice")
    p_unf.add_argument("binary", type=Path)
    p_unf.add_argument("target")

    p_sc = sub.add_parser("scope", help="Call-graph-scoped multi-shard inspection")
    p_sc.add_argument("binary", type=Path)
    p_sc.add_argument("target")
    p_sc.add_argument("--depth", type=int, default=1)

    p_sr = sub.add_parser("search", help="Two-stage epigenetic semantic search")
    p_sr.add_argument("binary", type=Path)
    p_sr.add_argument("query")
    p_sr.add_argument("--top-k", type=int, default=5)
    p_sr.add_argument("--model-id", default="simhash-tf-v1")

    p_cl = sub.add_parser("clones", help="Candidate near-duplicate detection via AST MinHash")
    p_cl.add_argument("binary", type=Path)
    p_cl.add_argument("--threshold", type=float, default=0.625)

    p_re = sub.add_parser("reindex-sem", help="Regenerate .karyon.sem offline from .karyon.ast")
    p_re.add_argument("binary", type=Path)
    p_re.add_argument("-o", "--output", type=Path, required=True)
    p_re.add_argument("--model-id", default="simhash-tf-v1")
    p_re.add_argument("--dim", type=int, default=DEFAULT_SEM_DIM)
    p_re.add_argument("--pubkey", type=Path, default=None)

    args = p.parse_args(argv)
    try:
        if args.cmd == "verify":
            res = verify_chromatin_elf(
                args.binary, pubkey_path=args.pubkey, strict_sem=not args.ignore_bad_sem
            )
        elif args.cmd == "sign":
            res = sign_chromatin_elf(args.binary, args.privkey, args.output, force=args.force)
        elif args.cmd == "keygen":
            kid = generate_ed25519_keypair(args.privkey, args.pubkey)
            res = {"ok": True, "key_id": kid, "privkey": str(args.privkey), "pubkey": str(args.pubkey)}
        elif args.cmd == "unfold":
            res = unfold_chromatin_elf(args.binary, args.target)
        elif args.cmd == "scope":
            with open(args.binary, "rb", buffering=0) as fp:
                _, secs, phdrs, _ = read_elf64_headers(fp.fileno())
                by_name = _sections_by_unique_name(secs, (".karyon.idx",), phdrs=phdrs)
                rd = KidxV3Reader(fp.fileno(), by_name[".karyon.idx"])
                root, neigh = rd.scope_neighborhood(args.target, depth=args.depth)
                res = {
                    "target": root["name"],
                    "depth": args.depth,
                    "shown_fns": len(neigh),
                    "total_fns": rd.header.num_fns,
                    "shards_decompressed": rd.shards_decompressed,
                    "total_shards": rd.header.num_shards,
                    "idx_bytes_read": rd.bytes_read,
                    "functions": [
                        {
                            "name": f["name"],
                            "hash": f["hash"][:12],
                            "effects": f["effects"],
                            "micro_tags": f["micro_tags"],
                        }
                        for f in neigh
                    ],
                }
        elif args.cmd == "search":
            res = search_chromatin_elf(
                args.binary, args.query, top_k=args.top_k, caller_model_id=args.model_id
            )
        elif args.cmd == "clones":
            with open(args.binary, "rb", buffering=0) as fp:
                fd = fp.fileno()
                _, secs, phdrs, _ = read_elf64_headers(fd)
                by_name = _sections_by_unique_name(secs, (".karyon.idx", ".karyon.sem"), phdrs=phdrs)
                rd = KidxV3Reader(fd, by_name[".karyon.idx"])
                ksem = decode_ksem(
                    _pread_exact(fd, by_name[".karyon.sem"].sh_offset, by_name[".karyon.sem"].sh_size)
                )
                if ksem.minhash is None:
                    res = {"clones": [], "suppressed_clusters": 0, "truncated": False}
                else:
                    cl = minhash_clones(ksem.minhash, threshold=args.threshold)
                    res = {
                        "threshold": args.threshold,
                        "suppressed_clusters": cl["suppressed_clusters"],
                        "truncated": cl["truncated"],
                        "clones": [
                            {
                                "fn_a": rd.get_fn_by_id(u)["name"],
                                "fn_b": rd.get_fn_by_id(v)["name"],
                                "jaccard_est": round(j, 3),
                            }
                            for u, v, j in cl["pairs"]
                        ],
                    }
        elif args.cmd == "reindex-sem":
            res = reindex_sem_elf(
                args.binary,
                args.output,
                new_model_id=args.model_id,
                dim=args.dim,
                pubkey_path=args.pubkey,
            )
        else:
            raise ChromatinError("E_CLI", f"Unknown command: {args.cmd}")
        print(json.dumps(res, indent=2))
        return 0
    except ChromatinError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": exc.message}))
        return 1
    except OSError as exc:
        print(json.dumps({"ok": False, "code": "E_IO", "message": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
