#!/usr/bin/env python3
"""
build_all.py — One-command build for Self-Hosted KaryonOS UEFI (BOOTX64.EFI + esp.img).

Works completely standalone with `zig` + `lld` (no external Chromatin repo required!).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import mk_esp  # noqa: E402


def _find_tool(env_var: str, exe_name: str, fallbacks: list[Path]) -> str:
    env_val = os.environ.get(env_var)
    if env_val and Path(env_val).exists():
        return env_val
    found = shutil.which(exe_name)
    if found:
        return found
    for p in fallbacks:
        if p.exists():
            return str(p)
    raise FileNotFoundError(f"Could not find `{exe_name}` in PATH (or set {env_var}).")


def main() -> None:
    build_dir = _HERE / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    zig = _find_tool("ZIG_EXE", "zig", [Path(r"C:\tools\zig-0.16.0\zig.exe")])
    lld = _find_tool("LLD_EXE", "lld", [Path(r"C:\tools\jai\bin\lld.exe")])

    sup_obj = build_dir / "supervisor.obj"
    boot_efi = build_dir / "BOOTX64.EFI"
    esp_img = build_dir / "esp.img"

    print("[1/3] Compiling UEFI supervisor and in-guest compiler -> build/BOOTX64.EFI...")
    subprocess.run(
        [
            zig, "cc", "-target", "x86_64-uefi", "-ffreestanding",
            "-fno-stack-protector", "-mno-stack-arg-probe", "-O2", "-Wall", "-Wextra",
            "-I", str(_HERE / "uefi"), "-c", str(_HERE / "uefi" / "supervisor.c"), "-o", str(sup_obj),
        ],
        check=True,
    )
    print("[2/3] Linking build/BOOTX64.EFI...")
    subprocess.run(
        [
            lld, "-flavor", "link", "/subsystem:efi_application", "/entry:EfiMain", "/timestamp:0",
            "/nodefaultlib", "/dynamicbase", f"/out:{boot_efi}", str(sup_obj),
        ],
        check=True,
    )

    print("[3/3] Packing bootable FAT32 UEFI ESP -> build/esp.img (with self-hosted .KRN sources)...")
    mk_esp.build_esp_image(
        boot_efi,
        None,
        esp_img,
        extra_karyon_files={
            "KERNEL.KRN": _HERE / "kernel.krn",
            "DESKTOP.KRN": _HERE / "desktop.krn",
            "CALC.KRN": _HERE / "apps" / "calc.krn",
            "SHADER.KRN": _HERE / "apps" / "shader.krn",
            "ASTVIEW.KRN": _HERE / "apps" / "astview.krn",
            "AGENT.KRN": _HERE / "apps" / "agent.krn",
            "EDITOR.KRN": _HERE / "apps" / "editor.krn",
        },
    )
    print("Done! Run `python run_qemu.py` (or `python run_qemu.py --no-bridge` for offline mode).")


if __name__ == "__main__":
    main()
