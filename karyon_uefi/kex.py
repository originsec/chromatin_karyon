#!/usr/bin/env python3
"""Inspect a KaryonOS disk or .KEX file without executing guest code."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
import mmap
from pathlib import Path
import struct
import subprocess
import sys

try:
    from compression import zstd  # Python 3.14+
except ImportError:
    zstd = None

HEADER = struct.Struct("<4sHH8I48s32sHH")
RELOC = struct.Struct("<IHH")
INDEX = struct.Struct("<4sI65s65s65sIII65s")
FUNCTION = struct.Struct("<48s160sIIIHHBB16s8sIII65s")
TRACE_SIZE = 48


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


@dataclass
class File:
    """A logical byte range over one file or a FAT32 cluster chain."""

    disk: bytes | mmap.mmap
    size: int
    blocks: list[int]
    block_size: int

    @classmethod
    def direct(cls, data):
        return cls(data, len(data), [0], len(data))

    def read(self, start=0, size=None) -> bytes:
        end = self.size if size is None else start + size
        require(0 <= start <= end <= self.size, "read outside file")
        data = bytearray()
        while start < end:
            block, offset = divmod(start, self.block_size)
            count = min(self.block_size - offset, end - start)
            pos = self.blocks[block] + offset
            data.extend(self.disk[pos : pos + count])
            start += count
        return bytes(data)


def esp_files(disk: bytes | mmap.mmap) -> dict[str, File]:
    """Walk the MBR and FAT32 short names used by mk_esp.py and OVMF."""
    boot = struct.unpack_from("<I", disk, 446 + 8)[0] * 512
    require(disk[boot + 82 : boot + 90] == b"FAT32   ", "expected a KaryonOS FAT32 image")
    bps, spc, reserved, fats = struct.unpack_from("<HBHB", disk, boot + 11)
    fat_size = struct.unpack_from("<I", disk, boot + 36)[0] * bps
    fat = boot + reserved * bps
    data = fat + fats * fat_size
    block = spc * bps
    require(block > 0 and data < len(disk), "invalid FAT32 geometry")
    todo = [("", struct.unpack_from("<I", disk, boot + 44)[0])]
    used = set()
    files = {}

    def chain(cluster):
        blocks = []
        while cluster < 0x0FFFFFF8:
            pos = data + (cluster - 2) * block
            require(2 <= cluster < fat_size // 4 and pos + block <= len(disk)
                    and cluster not in used, "invalid or overlapping FAT chain")
            used.add(cluster)
            blocks.append(pos)
            cluster = struct.unpack_from("<I", disk, fat + 4 * cluster)[0] & 0x0FFFFFFF
        return blocks

    while todo:
        prefix, root = todo.pop()
        entries = b"".join(disk[i : i + block] for i in chain(root))
        for i in range(0, len(entries), 32):
            row = entries[i : i + 32]
            if row[0] == 0:
                break
            if row[0] in (0xE5, ord(".")) or row[11] & 0x08:
                continue  # deleted, dot directories, volume labels or long-name records
            name, ext = row[:8].decode("ascii").rstrip(), row[8:11].decode("ascii").rstrip()
            path = prefix + name + ("." + ext if ext else "")
            first = (struct.unpack_from("<H", row, 20)[0] << 16) | struct.unpack_from("<H", row, 26)[0]
            if row[11] & 0x10:
                todo.append((path + "/", first))
            else:
                size = struct.unpack_from("<I", row, 28)[0]
                blocks = chain(first) if first else []
                require(path not in files and size <= len(blocks) * block, "invalid FAT entry")
                files[path] = File(disk, size, blocks, block)
    return files


def string(raw: bytes) -> str:
    require(raw.endswith(b"\0"), "unterminated string")
    return raw.split(b"\0", 1)[0].decode("ascii")


@dataclass
class Slice:
    offset: int
    length: int
    raw_size: int
    digest: bytes


@dataclass
class Function:
    signature: str
    src_off: int
    calls: int
    source: Slice


class Kex:
    """Opening an index skips machine code and every source frame."""

    def __init__(self, file: File):
        self.file = file
        self.header = file.read(0, HEADER.size)
        (magic, arch, abi, self.kind, self.code_size, ro_size, self.relocs, trace_count,
         count, self.ast_size, prov_size, module, title, self.width, self.height) = HEADER.unpack(self.header)
        require((magic, arch, abi) == (b"KEX\x01", 0x8664, 2) and self.kind <= 2, "unsupported KEX")
        self.name, self.title = string(module), string(title)
        self.reloc_start = HEADER.size + self.code_size + ro_size
        self.idx_start = self.reloc_start + self.relocs * RELOC.size + trace_count * TRACE_SIZE
        self.ast_start = self.idx_start + INDEX.size + FUNCTION.size * count
        prov_start = self.ast_start + self.ast_size
        require(0 < count <= 128 and prov_start + prov_size == file.size, "bad KEX length")
        idx = file.read(self.idx_start, self.ast_start - self.idx_start)
        prov = self.prov = json.loads(file.read(prov_start, prov_size))
        require(sha256(idx).hexdigest() == prov["idx_sha256"], "index digest mismatch")
        tag, self.raw_size, root, raw_sha, ast_sha, *gap_fields = INDEX.unpack_from(idx)
        self.gaps = Slice(*gap_fields)
        require(tag == b"KIDX" and self.raw_size < 131072, "invalid KEX index")
        require((prov["module"], prov["num_fns"], prov["merkle_root"], prov["source_sha256"],
                 prov["ast_sha256"], prov["ast_raw_bytes"], prov["ast_zstd_bytes"]) ==
                (self.name, count, string(root), string(raw_sha), string(ast_sha), self.raw_size,
                 self.ast_size), "inconsistent KEX provenance")
        self.functions = {}
        end = 0
        for fields in FUNCTION.iter_unpack(idx[INDEX.size:]):
            name = string(fields[0])
            fn = Function(string(fields[1]), fields[4], int.from_bytes(fields[9], "little"), Slice(*fields[11:]))
            require(name and name not in self.functions and fn.src_off >= end, "bad KEX function")
            end = fn.src_off + fn.source.raw_size
            self.functions[name] = fn
        packed = raw = 0
        for part in [self.gaps, *(fn.source for fn in self.functions.values())]:
            require(part.offset == packed and 12 <= part.length <= part.raw_size + 12, "bad frame layout")
            raw += part.raw_size
            packed += part.length
        require(end <= raw == self.raw_size and packed == self.ast_size, "bad KEX source ranges")
        root = sha256(self.name.encode())
        for name, fn in sorted(self.functions.items()):
            root.update(name.encode() + string(fn.source.digest).encode())
        require(root.hexdigest() == prov["merkle_root"], "module root mismatch")

    def _decode(self, part: Slice) -> bytes:
        frame = self.file.read(self.ast_start + part.offset, part.length)
        magic, flag, size = struct.unpack_from("<IBI", frame)
        block = int.from_bytes(frame[9:12], "little")
        require((magic, flag, size) == (0xFD2FB528, 0xA0, part.raw_size) and
                block & 7 in (1, 5) and block >> 3 == len(frame) - 12, "bad KEX Zstd frame")
        if zstd is not None:
            decoder = zstd.ZstdDecompressor()
            raw = decoder.decompress(frame)
            require(decoder.eof and not decoder.unused_data, "expected one complete frame")
        else:
            try:
                raw = subprocess.check_output(["zstd", "-q", "-d", "-c"], input=frame)
            except FileNotFoundError:
                raise ValueError("install zstd or use Python 3.14+ to unfold source") from None
        require(len(raw) == part.raw_size and sha256(raw).hexdigest() == string(part.digest),
                "unfolded source digest mismatch")
        return raw

    def unfold(self, symbol: str) -> bytes:
        if symbol not in self.functions:
            matches = [name for name, fn in self.functions.items() if string(fn.source.digest).startswith(symbol)]
            require(len(matches) == 1, f"unknown or ambiguous symbol {symbol!r}")
            symbol = matches[0]
        return self._decode(self.functions[symbol].source)

    def verify(self) -> bytes:
        """Verify all sections, reconstruct the module, and return the original bytes."""
        runtime = bytearray(self.file.read(0, self.idx_start))
        runtime[36:40] = bytes(4)  # the size of the provenance record itself
        require(sha256(runtime).hexdigest() == self.prov["runtime_sha256"], "runtime digest mismatch")
        prev = 0
        for i in range(self.relocs):
            off, kind, target = RELOC.unpack_from(runtime, self.reloc_start + i * RELOC.size)
            pos = HEADER.size + off
            require(prev + 2 <= off <= self.code_size - 8 and runtime[pos : pos + 8] == bytes(8)
                    and 1 <= kind <= 5 and (kind <= 3 or target == 0), "bad relocation")
            prev = off + 8
        ast = self.file.read(self.ast_start, self.ast_size)
        require(sha256(ast).hexdigest() == self.prov["ast_sha256"], "source section digest mismatch")
        gaps = self._decode(self.gaps)
        out = bytearray()
        pos = 0
        for fn in self.functions.values():
            n = fn.src_off - len(out)
            out.extend(gaps[pos : pos + n])
            pos += n
            out.extend(self._decode(fn.source))
        out.extend(gaps[pos:])
        require(sha256(out).hexdigest() == self.prov["source_sha256"], "module source digest mismatch")
        return bytes(out)


def inspect(args, disk):
    if disk[:4] == b"KEX\x01":
        files = {args.image.stem.upper(): File.direct(disk)}
    else:
        files = {Path(path).stem: file for path, file in esp_files(disk).items()
                 if path.startswith("EFI/KARYON/") and path.endswith(".KEX")}
    if args.module:
        key = args.module.upper().removesuffix(".KEX")
        require(key in files, f"unknown module {args.module!r}")
        files = {key: files[key]}
    require(bool(files), "no KEX executables found")
    if args.unfold or args.source or args.index:
        require(len(files) == 1, "select one module")
    for key, file in sorted(files.items()):
        kex = Kex(file)
        if args.unfold:
            sys.stdout.buffer.write(kex.unfold(args.unfold) + b"\n")
        elif args.source:
            sys.stdout.buffer.write(kex.verify())
        elif args.index:
            for name, fn in kex.functions.items():
                calls = [s for i, s in enumerate(kex.functions) if fn.calls & (1 << i)]
                print(f"{string(fn.source.digest)[:12]}  {name}  {fn.signature}", end="")
                print("  calls " + ", ".join(calls) if calls else "")
        else:
            if args.verify:
                kex.verify()
            print(f"{key + '.KEX':13} {len(kex.functions):3} functions  {kex.code_size:6} B code  "
                  f"{kex.ast_size:5} B source  {kex.prov['merkle_root'][:12]}" + ("  OK" if args.verify else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="esp.img.gz, esp.img or a single .KEX file")
    parser.add_argument("module", nargs="?", help="disk module name, e.g. calc")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--index", action="store_true", help="list function hashes, signatures and calls")
    group.add_argument("--unfold", metavar="SYMBOL", help="read one function by name or unique hash prefix")
    group.add_argument("--verify", action="store_true", help="check all code, metadata and source")
    group.add_argument("--source", action="store_true", help="recover the complete original source")
    args = parser.parse_args()
    try:
        if args.image.suffix == ".gz":
            with gzip.open(args.image, "rb") as archive:
                inspect(args, archive.read())
        else:
            with args.image.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as disk:
                inspect(args, disk)
    except (OSError, struct.error, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
