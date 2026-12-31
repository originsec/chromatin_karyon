#!/usr/bin/env python3
"""
run_qemu.py — Boot KaryonOS v2 (Cedar & Sage UEFI Workstation) with USB-Tablet Mouse
and automatic COM3 Host Bridge + AGY ACP (Gemini Neon High) Agent Gateway!
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))


def find_qemu_and_ovmf(ovmf_override: Path | None = None) -> tuple[Path, Path]:
    qemu_candidates = [
        _HERE / "tools" / "qemu" / "qemu-system-x86_64.exe",
        Path(r"C:\Program Files\qemu\qemu-system-x86_64.exe"),
        Path("/opt/homebrew/bin/qemu-system-x86_64"),
        Path("/usr/local/bin/qemu-system-x86_64"),
        Path("/usr/bin/qemu-system-x86_64"),
    ]
    which_q = shutil.which("qemu-system-x86_64")
    if which_q:
        qemu_candidates.insert(0, Path(which_q))

    qemu = next((p for p in qemu_candidates if p.exists()), None)
    if not qemu:
        raise FileNotFoundError(
            "qemu-system-x86_64 not found. Install QEMU (e.g. `winget install SoftwareFreedomConservancy.QEMU`, "
            "`brew install qemu`, or `sudo apt install qemu-system-x86 ovmf`) and ensure it is in PATH."
        )

    ovmf_candidates: list[Path] = []
    if ovmf_override:
        ovmf_candidates.append(ovmf_override)
    env_ovmf = os.environ.get("KARYON_OVMF")
    if env_ovmf:
        ovmf_candidates.append(Path(env_ovmf))
    ovmf_candidates += [
        qemu.parent / "share" / "edk2-x86_64-code.fd",
        qemu.parent / "share" / "OVMF.fd",
        qemu.parent.parent / "share" / "qemu" / "edk2-x86_64-code.fd",
        Path("/opt/homebrew/share/qemu/edk2-x86_64-code.fd"),
        Path("/usr/local/share/qemu/edk2-x86_64-code.fd"),
        Path("/usr/share/OVMF/OVMF_CODE.fd"),
        Path("/usr/share/OVMF/OVMF_CODE_4M.fd"),
        Path("/usr/share/edk2/ovmf/OVMF_CODE.fd"),
        Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        Path("/usr/share/qemu/OVMF.fd"),
    ]
    ovmf = next((p for p in ovmf_candidates if p.exists()), None)
    if not ovmf:
        raise FileNotFoundError(
            f"OVMF UEFI firmware not found near {qemu.parent}. Pass `--ovmf /path/to/OVMF_CODE.fd` or set KARYON_OVMF."
        )
    return qemu, ovmf


def main() -> None:
    ap = argparse.ArgumentParser(description="Boot KaryonOS v2 UEFI Desktop + Live Agent Bridge")
    ap.add_argument("--esp", type=Path, help="Use an existing disk image instead of build/esp.img")
    ap.add_argument("--ovmf", type=Path, default=None, help="Path to OVMF / edk2-x86_64-code.fd firmware")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--no-bridge", action="store_true", help="Run completely offline without COM3 LLM relay")
    ap.add_argument("--backend", choices=["agy", "openai", "opencode"], default="agy", help="LLM relay backend")
    ap.add_argument("--hot-port", type=int, default=5555)
    ap.add_argument("--mon-port", type=int, default=4444)
    ap.add_argument("--log-file", type=Path, default=None)
    args = ap.parse_args()

    qemu, ovmf = find_qemu_and_ovmf(args.ovmf)
    if args.esp is None:
        args.esp = _HERE / "build" / "esp.img"
        if not args.esp.exists():
            # Keep the distribution image pristine. Edits persist on the writable copy.
            args.esp.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(_HERE / "esp.img.gz", "rb") as archive:
                image = archive.read()
            with args.esp.open("xb") as disk:
                disk.write(image)
            del image
    if not args.esp.is_file():
        ap.error(f"Disk image not found: {args.esp}")

    cmd = [
        str(qemu),
        "-machine", "q35",
        "-m", "256M",
        "-device", "qemu-xhci",
        "-device", "usb-tablet",
        "-drive", f"if=pflash,format=raw,readonly=on,file={ovmf}",
        "-drive", f"format=raw,file={args.esp}",
    ]
    if args.log_file:
        cmd += ["-serial", f"file:{args.log_file}"]
    else:
        cmd += ["-serial", "stdio"]
    cmd += [
        "-serial", "none",
        "-serial", f"tcp:127.0.0.1:{args.hot_port},server=on,wait=off",
        "-monitor", f"tcp:127.0.0.1:{args.mon_port},server=on,wait=off",
        "-net", "none",
    ]
    if args.headless:
        cmd += ["-display", "none"]

    bridge_proc = None
    if not args.no_bridge:
        def start_bridge():
            time.sleep(0.8)
            nonlocal bridge_proc
            bridge_proc = subprocess.Popen(
                [sys.executable, str(_HERE / "host_bridge.py"), "--port", str(args.hot_port), "--backend", args.backend]
            )
        threading.Thread(target=start_bridge, daemon=True).start()

    print("Launching KaryonOS v2 Picotron UEFI:", " ".join(cmd), flush=True)
    try:
        rc = subprocess.call(cmd)
    finally:
        if bridge_proc is not None:
            bridge_proc.terminate()
    sys.exit(rc)


if __name__ == "__main__":
    main()
