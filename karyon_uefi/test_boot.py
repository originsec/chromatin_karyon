#!/usr/bin/env python3
"""Exercise real KEX loading, editing and persistence in two offline QEMU boots."""

from __future__ import annotations

import argparse
import contextlib
import gzip
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from host_bridge import Com3Bridge
from kex import Kex, esp_files
from mk_esp import MODULES

HERE = Path(__file__).resolve().parent
DOT = """(mod guest_dot
  (extern host_fill_rect ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (rw i64) (rh i64) (rgb i64)) void (write) "host_fill_rect")
  (fn color () i64 () 0xCC1122)
  (fn app_init ((s buf_i64) (w i64) (h i64)) void (write) (put s 0 1))
  (fn app_tick ((s buf_i64) (dt i64) (frame i64)) void (write) (put s 0 1))
  (fn app_on_key ((s buf_i64) (ch i64) (scan i64)) void (write) (put s 0 1))
  (fn app_on_mouse ((s buf_i64) (x i64) (y i64) (btn i64) (click i64)) void (write) (put s 0 1))
  (fn app_render ((s buf_i64) (fb buf_u8) (stride i64) (fw i64) (fh i64) (wx i64) (wy i64) (ww i64) (wh i64)) void (write)
    (host_fill_rect fb stride fw fh (+ wx 40) (+ wy 38) 88 88 (color))))"""


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def modules(image, names):
    files = esp_files(image.read_bytes())
    wanted = {f"EFI/KARYON/{name.upper()}.KEX": name for name in names}
    # OVMF may persist firmware variables at the root after boot.
    check(set(files) - {"NVVARS"} == set(wanted) | {"EFI/BOOT/BOOTX64.EFI"}, f"unexpected FAT contents {list(files)}")
    return {name: Kex(files[path]) for path, name in wanted.items()}


class Guest:
    def __init__(self, image, log):
        self.image = image
        self.logfile = log
        self.relay = Com3Bridge(port=port(), backend="offline")

    def log(self):
        return self.logfile.read_text(errors="replace") if self.logfile.exists() else ""

    def wait(self, marker, start=0):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            log = self.log()
            if marker in log[start:]:
                return
            if '"fatal"' in log or self.process.poll() is not None:
                break
            time.sleep(0.05)
        raise AssertionError(f"missing {marker!r}\n{self.log()[-800:]}")

    @contextlib.contextmanager
    def run(self, names):
        mon = port()
        while mon == self.relay.port:
            mon = port()
        self.process = subprocess.Popen([
            sys.executable, str(HERE / "run_qemu.py"), "--headless", "--no-bridge", "--qmp",
            "--esp", str(self.image), "--log-file", str(self.logfile),
            "--mon-port", str(mon), "--hot-port", str(self.relay.port),
        ])
        try:
            self.relay.connect()
            with socket.create_connection(("127.0.0.1", mon), timeout=5) as self.monitor, \
                    self.monitor.makefile("rb") as self.events:
                check("QMP" in json.loads(self.events.readline()), "missing QMP greeting")
                self.qmp("qmp_capabilities")
                try:
                    self.wait('"boot_ready"')
                    time.sleep(0.25)
                    log = self.log()
                    for name in names:
                        check(f"[KEX] loaded {name}.KEX" in log, log)
                    check("[KEX] source" not in log and "[KEX] compiling" not in log, log)
                    yield
                finally:
                    # QEMU may close the socket before acknowledging quit.
                    with contextlib.suppress(ConnectionError):
                        self.monitor.sendall(b'{"execute":"quit"}\n')
        finally:
            if self.relay.sock:
                self.relay.sock.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=5)

    def qmp(self, command, **arguments):
        request = {"execute": command, "arguments": arguments}
        self.monitor.sendall((json.dumps(request) + "\n").encode())
        while True:
            reply = json.loads(self.events.readline())
            if "event" in reply:
                continue
            check("return" in reply, reply)
            return reply["return"]

    def screen(self, label):
        path = self.image.parent / f"{label}.ppm"
        self.qmp("screendump", filename=str(path))
        return path.read_bytes()

    def keys(self, *keys):
        for key in keys:
            reply = self.qmp("human-monitor-command", **{"command-line": f"sendkey {key} 50"})
            check(not reply, f"sendkey {key} failed: {reply}")
            time.sleep(0.30 if key.startswith("f") else 0.14)

    def click(self, x, y):
        # Exercise the real tablet and EFI driver. HMP mouse_move only sends relative motion.
        self.qmp("input-send-event", events=[
            {"type": "abs", "data": {"axis": "x", "value": x * 32767 // 1023}},
            {"type": "abs", "data": {"axis": "y", "value": y * 32767 // 767}},
        ])
        time.sleep(0.10)
        for down in (True, False):
            self.qmp("input-send-event", events=[
                {"type": "btn", "data": {"button": "left", "down": down}},
            ])
            time.sleep(0.12)

    def tool(self, command, body=None, save=None):
        """Simulate a model reply. The guest's actual agent parses and runs it."""
        start = len(self.log())
        text = f"TOOL: {command}\n" + (f"{body}\n---END---\n" if body else "")
        check(self.relay.send_kmsg(7, text) == "ACK", f"failed to send {command}")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.relay.req_queue.empty():
                with contextlib.suppress(socket.timeout):
                    self.relay._consume_req_bytes(self.relay.sock.recv(4096))
                continue
            request = self.relay.req_queue.get_nowait()
            if request["op"] != "llm_tool":
                continue
            result = request["a"].split("] ", 1)[-1].strip()
            if save:
                check(result.startswith("OK "), f"{command} failed: {result}")
                self.wait(f"[KEX] saved {save}.KEX", start)
            return result
        raise TimeoutError(f"{command}\n{self.log()[-500:]}")


def edit_sky(guest, desktop):
    """Page the sidebar, then edit a multiline draft with the keyboard and tablet."""
    # The default sidebar fits 15 entries. Check an entire page in both directions.
    functions = list(desktop.functions.values())
    for key, row in (("pgdn", 15), ("pgup", 0)):
        start = len(guest.log())
        guest.keys(key)
        guest.click(174, 460)  # first visible function
        guest.wait("[KEX] source desktop.KEX ", start)
        part = functions[row].source
        frame = f"[KEX] source desktop.KEX {desktop.ast_start + part.offset}+{part.length}"
        check(frame in guest.log()[start:], f"sidebar {key}")

    # Start after ')'. Replace all six digits without deleting the closing paren.
    guest.keys("left", "left", *(["backspace"] * 5), "delete", *"972210")
    # The first character is at x=298 in the default 8 px font. Split before
    # the space ahead of the literal, leaving an empty line between two long ones.
    guest.click(298 + 27 * 8 + 3, 460)
    guest.keys("ret", "ret", "spc", "home", "right", "right", "right", "right")
    # Cross the empty line at column 4, retype the space after 'fn', then
    # cross back at column 5. Only the second hex digit should change here.
    guest.keys("up", "up", "left", "delete", "spc", "right", "down", "down", "delete", "9")
    guest.keys("end", "left", "backspace", "1")
    guest.screen("multiline")
    return b"(fn theme_sky_top () i64 ()\n\n  0x992211)"


def edit_wrapped_line(guest, calc):
    # The signature of app_tick wraps after 'fra' in the 46-column pane.
    # Move up from the body, Home to the start of that visual row, then
    # rename the unused 'frame' argument without changing the physical line.
    guest.click(174, 460 + 6 * 17)
    guest.keys("up", "home", "right", "right", "shift-minus", "n", "o")
    guest.screen("wrapped")
    start = len(guest.log())
    guest.click(292, 430)
    guest.wait("[KEX] saved calc.KEX", start)
    original = calc.unfold("app_tick")
    updated = original.replace(b"(frame i64)", b"(frame_no i64)")
    check(guest.tool("unfold_app calc app_tick").encode() == updated, "wrapped edit")
    return original, updated


def exercise(image):
    initial = modules(image, MODULES)
    expected = {name: module.verify() for name, module in initial.items()}
    targets = {"desktop": "os theme_sky_top", "kernel": "kernel title_h", "calc": "app calc calc_lcd_bg",
               "shader": "app shader tri_wave", "astview": "app astview abs_i64", "editor": "app editor status_text",
               "agent": "app agent is_ws"}
    guest = Guest(image, image.with_suffix(".log"))
    with guest.run(MODULES):
        print("Seven native modules loaded without compilation or source reads.", flush=True)
        for name, target in targets.items():
            module = initial[name]
            symbol = target.split()[-1]
            part = module.functions[symbol].source
            start = len(guest.log())
            check(module.name in guest.tool("inspect_" + target.rsplit(" ", 1)[0]), f"inspect {name}")
            check("[KEX] source" not in guest.log()[start:], "inspect touched source")
            check(guest.tool("unfold_" + target).encode() == module.unfold(symbol), f"unfold {name}")
            reads = [line for line in guest.log()[start:].splitlines() if line.startswith("[KEX] source")]
            check(reads == [f"[KEX] source {name}.KEX {module.ast_start + part.offset}+{part.length}"], reads)

        # Type a draft, let the agent change a different app, then save the draft.
        guest.keys("f4", "f2", "f3", "4", "2", "shift-equal", "8", "equal", "f2")
        sky = edit_sky(guest, initial["desktop"])
        calc_fn = "(fn calc_lcd_bg () i64 () 0x331122)"
        guest.tool("patch_app calc calc_lcd_bg", calc_fn, save="calc")
        guest.keys("f2")
        guest.click(292, 430)
        guest.wait("[KEX] saved desktop.KEX")
        check(guest.tool("unfold_os theme_sky_top").encode() == sky, "multiline edit")
        expected["desktop"] = expected["desktop"].replace(initial["desktop"].unfold("theme_sky_top"), sky)
        screen = guest.screen("editor")
        check(bytes.fromhex("992211") * 32 in screen and bytes.fromhex("331122") * 32 in screen, "colors")

        # Open the calculator in the editor. A stale draft must not overwrite a newer agent change.
        start = len(guest.log())
        guest.click(410, 430)
        guest.wait("[KEX] source calc.KEX", start)
        guest.screen("calculator")
        updated = calc_fn.replace("331122", "336644")
        guest.tool("patch_app calc calc_lcd_bg", updated, save="calc")
        guest.keys("f2")
        start = len(guest.log())
        guest.click(292, 430)
        check("[KEX] compiling" not in guest.log()[start:], "stale draft overwritten")
        check(guest.tool("unfold_app calc calc_lcd_bg") == updated, "calculator edit lost")
        expected["calc"] = expected["calc"].replace(b"0x1A2623", b"0x336644", 1)
        check("OK " not in guest.tool("patch_app calc calc_lcd_bg", "(fn calc_lcd_bg ("), "bad edit accepted")

        original, updated = edit_wrapped_line(guest, initial["calc"])
        expected["calc"] = expected["calc"].replace(original, updated)

        for name, old, new in [
            ("kernel", "24)", "(+ 12 12))"), ("agent", "== c 32", "== 32 c"),
            ("astview", "(< v 0)", "(> 0 v)"), ("shader", "band x", "band (+ x 1)"),
            ("editor", "Unfolded from .KEX", "Opened from .KEX"),
        ]:
            target = targets[name]
            source = guest.tool("unfold_" + target)
            replacement = source.replace(old, new, 1)
            check(source != replacement, f"test edit missing for {name}")
            guest.tool("patch_" + target, replacement, save=name)
            expected[name] = expected[name].replace(source.encode(), replacement.encode(), 1)

        guest.tool("spawn_app dot 220 180 Square", DOT, save="dot")
        check("0xCC1122" in guest.tool("unfold_app dot color"), "spawned app missing")
        guest.tool("patch_app dot color", "(fn color () i64 () 0x33DD22)", save="dot")
        expected["dot"] = DOT.replace("0xCC1122", "0x33DD22").encode()
        targets["dot"] = "app dot color"
        guest.screen("spawned")
        check('"event":"app_rollback"' not in guest.log() and "save failed" not in guest.log(), "guest error")

    saved = modules(image, expected)
    for name, module in saved.items():
        check(module.verify() == expected[name], f"saved source for {name} differs")
    print("All seven edits and a new app verified on the FAT disk. No loose files.", flush=True)
    guest = Guest(image, image.with_suffix(".reboot.log"))
    with guest.run(expected):
        guest.screen("reboot")
        for name, target in targets.items():
            check(guest.tool("unfold_" + target).encode() == saved[name].unfold(target.split()[-1]),
                  f"unfold after reboot failed for {name}")
        check(guest.tool("unfold_app calc app_tick").encode() == saved["calc"].unfold("app_tick"),
              "wrapped edit lost after reboot")
        check(guest.tool("open_ast dot").startswith("OK "), "AST failed")
        guest.screen("trace")
        check("[KEX] compiling" not in guest.log(), "unexpected compilation on reboot")
    print("All eight modules loaded, unfolded and ran after reboot.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=HERE / "esp.img.gz", help="fresh disk to COPY for testing")
    parser.add_argument("--artifacts", type=Path, help="keep disk, serial logs and screenshots in a new directory")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=HERE) as temp:
        root = args.artifacts.resolve() if args.artifacts else Path(temp)
        if args.artifacts:
            root.mkdir(parents=True, exist_ok=False)
        image = root / "test.img"
        data = args.image.read_bytes()
        image.write_bytes(gzip.decompress(data) if args.image.suffix == ".gz" else data)
        exercise(image)


if __name__ == "__main__":
    main()
