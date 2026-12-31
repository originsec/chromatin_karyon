#!/usr/bin/env python3
"""
mk_esp.py — Pure-Python Bootable FAT32 UEFI System Partition (ESP) Image Builder.

Builds an MBR-partitioned 36 MB FAT32 disk image (type 0xEF EFI System Partition)
containing:
  \\EFI\\BOOT\\BOOTX64.EFI
  \\EFI\\KARYON\\GOOD.EFI
Zero external tools required; boots cleanly under OVMF/EDK2 and real UEFI firmware.
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path

SECTOR = 512
SPC = 1  # 1 sector per cluster (512 bytes) -> simple, >65525 clusters -> valid FAT32!
PART_START_LBA = 2048
PART_SECTORS = 70000  # ~35 MB (> 65525 clusters for spec-compliant FAT32)
TOTAL_SECTORS = PART_START_LBA + PART_SECTORS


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


def build_esp_image(
    bootx64: Path,
    good_efi: Path | None,
    out_img: Path,
    calc_efi: Path | None = None,
    extra_karyon_files: dict[str, Path] | None = None,
) -> None:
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
    good_data = good_efi.read_bytes() if (good_efi and good_efi.exists()) else b""
    calc_entries: list[bytes] = []
    if good_data:
        good_file_cl = alloc_chain(good_data)
        calc_entries.append(_dirent(_dos83("GOOD.EFI"), 0x20, good_file_cl, len(good_data)))
    if calc_efi and calc_efi.exists():
        calc_data = calc_efi.read_bytes()
        calc_file_cl = alloc_chain(calc_data)
        calc_entries.append(_dirent(_dos83("CALC.EFI"), 0x20, calc_file_cl, len(calc_data)))
    if extra_karyon_files:
        for dos_name, fpath in extra_karyon_files.items():
            if fpath and fpath.exists():
                fdata = fpath.read_bytes()
                fcl = alloc_chain(fdata)
                calc_entries.append(_dirent(_dos83(dos_name), 0x20, fcl, len(fdata)))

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
        *calc_entries,
    ])

    # Write both FAT copies
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    for fi in range(num_fats):
        foff = p0 + (reserved_sectors + fi * fat_sectors) * SECTOR
        img[foff : foff + len(fat_bytes)] = fat_bytes

    out_img.parent.mkdir(parents=True, exist_ok=True)
    out_img.write_bytes(img)
    print(f"Built bootable FAT32 ESP image: {out_img} ({len(img) // (1024*1024)} MB, "
          f"BOOTX64.EFI={len(boot_data)}B, GOOD.EFI={len(good_data)}B)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build bootable FAT32 UEFI ESP disk image")
    ap.add_argument("--boot", type=Path, default=Path(__file__).parent / "build" / "BOOTX64.EFI")
    ap.add_argument("--good", type=Path, default=Path(__file__).parent / "build" / "GOOD.EFI")
    ap.add_argument("-o", "--out", type=Path, default=Path(__file__).parent / "build" / "esp.img")
    args = ap.parse_args()
    build_esp_image(args.boot, args.good, args.out)


if __name__ == "__main__":
    main()
