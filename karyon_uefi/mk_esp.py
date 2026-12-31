#!/usr/bin/env python3
"""Build a FAT32 ESP containing BOOTX64.EFI and seven KEX executables."""

from __future__ import annotations

import argparse
import mmap
import struct
from pathlib import Path

from kex import esp_files

MODULES = ("kernel", "desktop", "calc", "shader", "astview", "agent", "editor")
SECTOR = 512
SPC = 1  # 1 sector per cluster (512 bytes) -> simple, >65525 clusters -> valid FAT32!
PART_START_LBA = 2048
PART_SECTORS = 70000  # ~35 MB (> 65525 clusters for spec-compliant FAT32)
TOTAL_SECTORS = PART_START_LBA + PART_SECTORS


def working_image(build: Path) -> Path:
    """Never boot over, replace or silently discard a pre-KEX working disk."""
    path = build / "esp.img"
    alternate = build / "esp-kex.img"
    if alternate.exists():
        return alternate
    if path.is_file() and path.stat().st_size >= TOTAL_SECTORS * SECTOR:
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as disk:
            if any(name.endswith(".KRN") for name in esp_files(disk)):
                print(f"Leaving the earlier source-based disk at {path}. Using {alternate}.")
                return alternate
    return path


def _dos83(name: str) -> bytes:
    if "." in name:
        base, ext = name.rsplit(".", 1)
    else:
        base, ext = name, ""
    return (base.upper()[:8].ljust(8) + ext.upper()[:3].ljust(3)).encode("ascii")


def _dirent(name83: bytes, attr: int, first_cluster: int, size: int) -> bytes:
    hi = (first_cluster >> 16) & 0xFFFF
    lo = first_cluster & 0xFFFF
    return struct.pack(
        "<11sBBBHHHHHHHI",
        name83,
        attr,
        0,
        0,
        0,
        0x599E,
        0x599E,
        hi,
        0,
        0x599E,
        lo,
        size,
    )


def build_esp_image(bootx64: Path, module_dir: Path, out_img: Path) -> None:
    reserved_sectors = 32
    num_fats = 2
    # Compute FAT size in sectors
    data_sectors_est = PART_SECTORS - reserved_sectors
    fat_sectors = (data_sectors_est * 4 + SECTOR - 1) // SECTOR
    # Recompute with 2 FATs
    data_sectors = PART_SECTORS - reserved_sectors - num_fats * fat_sectors
    assert data_sectors >= 65525, "FAT32 requires >= 65525 clusters"

    img = bytearray(TOTAL_SECTORS * SECTOR)

    # 1. Protective/Standard MBR with 1 EFI System Partition (type 0xEF)
    mbr_part = struct.pack(
        "<BBBBBBBBII",
        0x80, 0xFE, 0xFF, 0xFF,
        0xEF, 0xFE, 0xFF, 0xFF,
        PART_START_LBA,
        PART_SECTORS,
    )
    img[446 : 446 + 16] = mbr_part
    img[510:512] = b"\x55\xAA"

    p0 = PART_START_LBA * SECTOR

    # 2. FAT32 BPB (Volume Boot Record) at partition sector 0
    bpb = bytearray(SECTOR)
    bpb[0:3] = b"\xEB\x58\x90"
    bpb[3:11] = b"KARYONOS"
    struct.pack_into("<H", bpb, 11, SECTOR)
    bpb[13] = SPC
    struct.pack_into("<H", bpb, 14, reserved_sectors)
    bpb[16] = num_fats
    struct.pack_into("<H", bpb, 17, 0)
    struct.pack_into("<H", bpb, 19, 0)
    bpb[21] = 0xF8
    struct.pack_into("<H", bpb, 22, 0)
    struct.pack_into("<H", bpb, 24, 63)
    struct.pack_into("<H", bpb, 26, 255)
    struct.pack_into("<I", bpb, 28, PART_START_LBA)
    struct.pack_into("<I", bpb, 32, PART_SECTORS)
    struct.pack_into("<I", bpb, 36, fat_sectors)
    struct.pack_into("<H", bpb, 40, 0)
    struct.pack_into("<H", bpb, 42, 0)
    struct.pack_into("<I", bpb, 44, 2)  # Root dir cluster = 2
    struct.pack_into("<H", bpb, 48, 1)  # FSInfo sector = 1
    struct.pack_into("<H", bpb, 50, 6)  # Backup boot sector = 6
    bpb[64] = 0x80
    bpb[66] = 0x29
    struct.pack_into("<I", bpb, 67, 0x4B524E31)
    bpb[71:82] = b"KARYON_ESP "
    bpb[82:90] = b"FAT32   "
    bpb[510:512] = b"\x55\xAA"
    img[p0 : p0 + SECTOR] = bpb
    img[p0 + 6 * SECTOR : p0 + 7 * SECTOR] = bpb  # Backup VBR

    # 3. FSInfo at sector 1
    fsi = bytearray(SECTOR)
    fsi[0:4] = b"RRaA"
    fsi[484:488] = b"rrAa"
    struct.pack_into("<I", fsi, 488, 0xFFFFFFFF)
    struct.pack_into("<I", fsi, 492, 0xFFFFFFFF)
    fsi[510:512] = b"\x55\xAA"
    img[p0 + SECTOR : p0 + 2 * SECTOR] = fsi

    # 4. FAT allocator helper
    fat = [0] * (fat_sectors * SECTOR // 4)
    fat[0] = 0x0FFFFFF8
    fat[1] = 0x0FFFFFFF
    next_cluster = [2]

    data_start_off = p0 + (reserved_sectors + num_fats * fat_sectors) * SECTOR

    def cluster_off(c: int) -> int:
        return data_start_off + (c - 2) * SPC * SECTOR

    def alloc_chain(data: bytes) -> int:
        n_cl = max(1, (len(data) + SPC * SECTOR - 1) // (SPC * SECTOR))
        first = next_cluster[0]
        if first + n_cl > data_sectors + 2:
            raise ValueError("KaryonOS files exceed FAT32 volume capacity")
        next_cluster[0] += n_cl
        for i in range(n_cl):
            c = first + i
            fat[c] = (c + 1) if (i + 1 < n_cl) else 0x0FFFFFFF
            chunk = data[i * SECTOR : (i + 1) * SECTOR]
            off = cluster_off(c)
            img[off : off + len(chunk)] = chunk
        return first

    # Allocate clusters:
    #   cluster 2 = root dir
    #   cluster 3 = \EFI
    #   cluster 4 = \EFI\BOOT
    #   cluster 5 = \EFI\KARYON
    root_cl = alloc_chain(b"\x00" * SECTOR)
    efi_cl = alloc_chain(b"\x00" * SECTOR)
    boot_cl = alloc_chain(b"\x00" * SECTOR)
    krn_cl = alloc_chain(b"\x00" * SECTOR)
    assert (root_cl, efi_cl, boot_cl, krn_cl) == (2, 3, 4, 5)

    boot_data = bootx64.read_bytes()
    boot_file_cl = alloc_chain(boot_data)
    executables: list[bytes] = []
    for stem in MODULES:
        filename = stem.upper() + ".KEX"
        data = (module_dir / filename).read_bytes()
        if not data.startswith(b"KEX\x01"):
            raise ValueError(f"Invalid Karyon executable: {filename}")
        executables.append(_dirent(_dos83(filename), 0x20, alloc_chain(data), len(data)))

    # Populate directory entries
    def write_dir(cl: int, entries: list[bytes]) -> None:
        buf = b"".join(entries)
        assert len(buf) <= SECTOR
        off = cluster_off(cl)
        img[off : off + len(buf)] = buf

    write_dir(root_cl, [
        _dirent(b"KARYON_ESP ", 0x08, 0, 0),
        _dirent(_dos83("EFI"), 0x10, efi_cl, 0),
    ])
    write_dir(efi_cl, [
        _dirent(b".          ", 0x10, efi_cl, 0),
        _dirent(b"..         ", 0x10, 0, 0),
        _dirent(_dos83("BOOT"), 0x10, boot_cl, 0),
        _dirent(_dos83("KARYON"), 0x10, krn_cl, 0),
    ])
    write_dir(boot_cl, [
        _dirent(b".          ", 0x10, boot_cl, 0),
        _dirent(b"..         ", 0x10, efi_cl, 0),
        _dirent(_dos83("BOOTX64.EFI"), 0x20, boot_file_cl, len(boot_data)),
    ])
    write_dir(krn_cl, [
        _dirent(b".          ", 0x10, krn_cl, 0),
        _dirent(b"..         ", 0x10, efi_cl, 0),
        *executables,
    ])

    # Write both FAT copies
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    for fi in range(num_fats):
        foff = p0 + (reserved_sectors + fi * fat_sectors) * SECTOR
        img[foff : foff + len(fat_bytes)] = fat_bytes

    out_img.parent.mkdir(parents=True, exist_ok=True)
    out_img.write_bytes(img)
    print(f"Built {out_img} with BOOTX64.EFI and {len(executables)} self-carrying KEX modules.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build bootable FAT32 UEFI ESP disk image")
    ap.add_argument("--boot", type=Path, default=Path(__file__).parent / "build" / "BOOTX64.EFI")
    ap.add_argument("--modules", type=Path, default=Path(__file__).parent / "build")
    ap.add_argument("-o", "--out", type=Path)
    args = ap.parse_args()
    build_esp_image(args.boot, args.modules, args.out or working_image(Path(__file__).parent / "build"))


if __name__ == "__main__":
    main()
