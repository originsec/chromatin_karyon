#!/usr/bin/env python3
"""Boot KaryonOS in QEMU with an absolute pointer and an optional agent relay."""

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
            "`brew install qemu`, or `sudo apt install qemu-system-x86 qemu-system-gui ovmf`) and ensure it is in PATH."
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


def display_options(qemu: Path, headless: bool) -> tuple[list[str], dict[str, str] | None]:
    """Select a local Linux window backend without changing the user's environment."""
    if headless:
        return ["-display", "none"], None
    if not sys.platform.startswith("linux"):
        return [], None  # QEMU chooses the native Windows or macOS display.

    def available(env=None):
        probe = subprocess.run(
            [str(qemu), "-display", "help"], env=env, capture_output=True, text=True, timeout=10,
        )
        if probe.returncode:
            return set()
        return {line.strip() for line in (probe.stdout + "\n" + probe.stderr).splitlines()}

    installed = available()
    for backend in ("gtk", "sdl"):
        if backend in installed:
            return ["-display", backend + ",gl=off"], None

    # A minimal system QEMU may be installed without its matching UI packages.
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    lib = data / "karyon-uefi" / "qemu" / "lib"
    if (lib / "qemu" / "ui-sdl.so").is_file():
        env = os.environ.copy()
        env["QEMU_MODULE_DIR"] = str(lib / "qemu")
        previous = env.get("LD_LIBRARY_PATH")
        env["LD_LIBRARY_PATH"] = str(lib) + (os.pathsep + previous if previous else "")
        if "sdl" in available(env):
            return ["-display", "sdl,gl=off"], env

    raise RuntimeError(
        "QEMU cannot open a desktop window. Install a matching display package "
        "(Arch: qemu-ui-sdl or qemu-ui-gtk, Debian/Ubuntu: qemu-system-gui), "
        "or use --headless to run without a window."
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Boot KaryonOS v2 UEFI Desktop + Live Agent Bridge")
    ap.add_argument("--esp", type=Path, help="Use an existing disk image instead of build/esp.img")
    ap.add_argument("--ovmf", type=Path, default=None, help="Path to OVMF / edk2-x86_64-code.fd firmware")
    ap.add_argument("--headless", action="store_true", help="Run without opening a desktop window")
    ap.add_argument("--tablet", choices=["virtio", "usb"], default="virtio",
                    help="Use an absolute pointer supported by the firmware (default: virtio)")
    ap.add_argument("--qmp", action="store_true", help="Use the JSON QMP monitor on --mon-port instead of HMP")
    ap.add_argument("--no-bridge", action="store_true", help="Run completely offline without COM3 LLM relay")
    ap.add_argument("--backend", choices=["agy", "openai", "opencode"], default="agy", help="LLM relay backend")
    ap.add_argument("--hot-port", type=int, default=5555)
    ap.add_argument("--mon-port", type=int, default=4444)
    ap.add_argument("--log-file", type=Path, default=None)
    args = ap.parse_args()

    qemu, ovmf = find_qemu_and_ovmf(args.ovmf)
    try:
        display, qemu_env = display_options(qemu, args.headless)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        ap.error(str(error))
    if args.esp is None:
        from mk_esp import working_image
        args.esp = working_image(_HERE / "build")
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
        "-name", "KaryonOS",
        "-machine", "q35",
        "-m", "256M",
        "-device", "qemu-xhci",
        "-device", "virtio-tablet-pci" if args.tablet == "virtio" else "usb-tablet",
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
        "-qmp" if args.qmp else "-monitor", f"tcp:127.0.0.1:{args.mon_port},server=on,wait=off",
        "-net", "none",
    ]
    cmd += display

    bridge_proc = None
    if not args.no_bridge:
        def start_bridge():
            time.sleep(0.8)
            nonlocal bridge_proc
            bridge_proc = subprocess.Popen(
                [sys.executable, str(_HERE / "host_bridge.py"), "--port", str(args.hot_port), "--backend", args.backend]
            )
        threading.Thread(target=start_bridge, daemon=True).start()

    print(f"Booting KaryonOS from {args.esp}", flush=True)
    if not args.headless:
        if "sdl,gl=off" in display:
            print("Press Ctrl+Alt+G to release the keyboard and mouse, then close the QEMU window.", flush=True)
        if args.no_bridge:
            print("Offline mode. F2 opens the editor, F4 opens the AST viewer. The AI relay is off.", flush=True)
    try:
        rc = subprocess.call(cmd, env=qemu_env)
    except KeyboardInterrupt:
        rc = 130
    finally:
        if bridge_proc is not None:
            bridge_proc.terminate()
    sys.exit(rc)


if __name__ == "__main__":
    main()
