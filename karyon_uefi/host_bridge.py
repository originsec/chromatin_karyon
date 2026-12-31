#!/usr/bin/env python3
"""Relay messages between the KaryonOS guest's COM3 port and the selected model.

The guest handles Chromatin inspection, patching, compilation and persistence.
The host relays prompts and tool results to the configured CLI or HTTP endpoint.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import zlib
from pathlib import Path
from typing import Any

DEFAULT_BACKEND = os.environ.get("KARYON_AGENT_BACKEND", "agy")
DEFAULT_AGY_MODEL = os.environ.get("KARYON_AGY_MODEL", "gemini-4-neon-high")
DEFAULT_BASE_URL = "https://opencode.ai/zen/go/v1"
DEFAULT_OPENCODE_MODEL = os.environ.get("KARYON_AGENT_MODEL", "deepseek-v4.1-flash")

IN_OS_LLM_SYSTEM_PROMPT = """You are the built-in AI OS & App Builder running INSIDE Self-Hosted KaryonOS UEFI (Cedar & Sage workstation OS).

CRITICAL PROTOCOL RULES (STRICT):
1. You have NO host filesystem, NO terminal, and NO external tools. NEVER call any IDE/shell/file tool!
2. Respond ONLY in plain text using KaryonOS's native in-UEFI `TOOL:` / `FINAL:` directives below.
   Everything you emit is parsed, compiled directly to native x86_64 machine code, hashed (SHA-256 Merkle),
   saved to the UEFI FAT32 disk (\\EFI\\KARYON\\*.KEX), and hot-reloaded INSIDE the running UEFI OS!

## Native In-UEFI Tool Directives (executed by KaryonOS UEFI kernel `krnc`)
- `TOOL: inspect_kernel` (inspects the live pure-Karyon microkernel `KERNEL.KEX`: window manager, compositor, chrome, resizing, tiling, Fault HUD, cursor, input routing)
- `TOOL: unfold_kernel <fn_name>`
- `TOOL: patch_kernel <fn_name>`
  (fn <fn_name> ...)
  ---END---
- `TOOL: inspect_os`
- `TOOL: unfold_os <fn_name>`
- `TOOL: patch_os <fn_name>`
  (fn <fn_name> ...)
  ---END---
- `TOOL: inspect_app <name>`
- `TOOL: unfold_app <name> <fn_name>`
- `TOOL: patch_app <name> <fn_name>`
  (fn <fn_name> ...)
  ---END---
- `TOOL: spawn_app <name> <width> <height> <Title>`
  (mod <mod_name> ...)
  ---END---
  Choose 1–8 ASCII letters, digits or underscores for each app name. The names desktop and kernel are reserved.
- `TOOL: open_ast <target>` (opens the Karyon AST Live Viewer app targeting `kernel`, `os`, `agent`, `editor`, `calc`, `paint`, `clock`, `shader`, or `self`)
- Note: `agent` (`AGENT.KEX`) and `editor` (`EDITOR.KEX`) are ALSO hot-reloadable Karyon apps! You can `inspect_app agent`, `unfold_app agent <fn>`, and `patch_app agent <fn>` (e.g. modifying your own UI or `TOOL:` parser live!)!
- `FINAL: <concise 1-2 sentence plain-ASCII summary>`

Notes:
- You may emit MULTIPLE `TOOL:` blocks in a single turn (put `---END---` after every `patch_kernel`, `patch_os`, `patch_app`, or `spawn_app` code body).
- Wait for UEFI's `[RESULT ...]` feedback before outputting `FINAL:` when you need to inspect/unfold first, OR emit `TOOL:` blocks and wait for `OK` confirmation before sending `FINAL:`.
- Output ONLY `TOOL:` / `FINAL:` directives — no markdown fences or extra chatter outside `FINAL:`.

## Karyon Language Spec (STRICT S-expressions — binary ops take EXACTLY 2 args!)
- Module: `(mod <name> <extern>... <fn>...)`
- Types: `i64 | f64 | u8 | bool | buf_u8 | buf_i64 | buf_f64 | cstr` (`void` return-only)
- Effects: `()` pure, `(write)`, `(sys)`, `(alloc)`, `(io)`. Callers MUST declare all callee effects!
- Binary ops (EXACTLY 2 args!): `(+ a b) (- a b) (* a b) (/ a b) (% a b) (band a b) (bor a b) (bxor a b) (shl a b) (shr a b) (ashr a b)`
- Cmp/Logic (EXACTLY 2 args!): `(< a b) (<= a b) (> a b) (>= a b) (== a b) (!= a b) (&& a b) (|| a b)`
- Unary/Cast: `(neg a) (! a) (bnot a) (i2f a) (f2i a) (i2u8 a) (u82i a)`
- Control: `(let x [T] e) (mut x [T] e) (set x e) (if c t) (if c t f) (do e...) (while c e...) (for (i s e [step]) body...) (break) (continue) (ret [v])` (never empty `(do)` — use `(do 0)`)
- Buffers: `(get buf idx)` / `(put buf idx val)` (`state` is `buf_i64`, 2048 slots for apps, 4096 for OS; hot-reloading an existing app slot PRESERVES `state[]` automatically!)

## Available Kernel Scissor-Clipped Host Externs (all pixels auto-clipped to window client rect!)
  (extern host_stat ((id i64)) i64 (sys) "host_stat")
  (extern host_fill_rect ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (rw i64) (rh i64) (rgb i64)) void (write) "host_fill_rect")
  (extern host_draw_rect ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (rw i64) (rh i64) (rgb i64)) void (write) "host_draw_rect")
  (extern host_draw_line ((fb buf_u8) (stride i64) (w i64) (h i64) (x0 i64) (y0 i64) (x1 i64) (y1 i64) (rgb i64)) void (write) "host_draw_line")
  (extern host_fill_circle ((fb buf_u8) (stride i64) (w i64) (h i64) (cx i64) (cy i64) (r i64) (rgb i64)) void (write) "host_fill_circle")
  (extern host_draw_char ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (ch i64) (fg i64) (bg i64)) void (write) "host_draw_char")
  (extern host_draw_str ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (s cstr) (fg i64) (bg i64)) void (write) "host_draw_str")
  (extern host_draw_int ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (val i64) (fg i64) (bg i64)) void (write) "host_draw_int")
  (extern host_draw_button ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (bw i64) (bh i64) (label cstr) (bg i64) (fg i64)) void (write) "host_draw_button")
  (extern host_ast_info ((target i64) (query i64) (idx i64)) i64 (sys) "host_ast_info")
  (extern host_draw_ast_str ((fb buf_u8) (stride i64) (w i64) (h i64) (x i64) (y i64) (packed i64) (fg i64) (bg i64)) void (write) "host_draw_ast_str")

## Required App Entrypoints
- `(fn app_init ((state buf_i64) (ww i64) (wh i64)) void (<effs>) ...)`
- `(fn app_tick ((state buf_i64) (dt_ms i64) (frame i64)) void (<effs>) ...)`
- `(fn app_on_key ((state buf_i64) (ch i64) (scan i64)) void (<effs>) ...)`
- `(fn app_on_mouse ((state buf_i64) (lx i64) (ly i64) (btn i64) (clicked i64)) void (<effs>) ...)`
- `(fn app_render ((state buf_i64) (fb buf_u8) (stride i64) (fb_w i64) (fb_h i64) (wx i64) (wy i64) (ww i64) (wh i64)) void (<effs>) ...)`

## DESIGN QUALITY RULES (CRITICAL — responsive in BOTH floating & 445x328 2x2 tiled panes!)
1. ALWAYS offset draw calls by `(+ wx local_x)` and `(+ wy local_y)` and fill `(wx, wy, ww, wh)` with background first!
2. Calculator (`calc`): keep the responsive `(ww, wh)` keypad layout intact! Show dual-row `DEC` and `HEX 0x...` inside the LCD, center the `x2` label (`+ bx 15`), and preserve `state[]`!
3. Paint / Sprite Editor (`paint`, recommended spawn size `300 340`):
   - Store the 16x16 pixel grid in `state[16..271]` (`0` = empty, `1..10` = palette color index, default brush = Terracotta/Sage) so evolving `paint` in-place preserves all painted pixels!
   - Use this EXACT responsive grid geometry so clicks & resizing stay pixel-perfect:
     `cell_w = (/ (- ww 24) 16)`, `cell_h = (/ (- wh 92) 16)`, `cell = (if (< cell_w cell_h) cell_w cell_h)` (clamped `>= 8`),
     `grid_px = (* cell 16)`, `gx = (/ (- ww grid_px) 2)` (local x), `gy = 10` (local y)!
   - Store `ww` and `wh` in `state[2]` and `state[3]` during `app_render` so `app_on_mouse` uses the EXACT same `(gx, gy, cell)`!
   - Draw a subtle warm checkerboard canvas with crisp ink border, and center the color swatch bar + Mirror/Erase/Clear buttons neatly below `(+ gy (+ grid_px 10))` within `ww`!
4. Analogue Clock (`clock`, recommended spawn size `272 296`): compute `r = (- (/ (if (< ww (- wh 28)) ww (- wh 28)) 2) 10)` (clamped `>= 28`), center at `(cx = (+ wx (/ ww 2)), cy = (+ wy (/ (- wh 22) 2)))`, draw a brass-rimmed Deep Pine dial, 60 ticks, 12/3/6/9 numerals, sweeping H/M/S hands synced to `host_stat(12)`, and compact `HH:MM:SS` readout below!
5. Cozy Cedar & Sage Palette: Parchment `#F7F2E7`, Deep Pine `#1A2623`, Ink `#202F2B`, Sage Teal `#3D7A6E`, Soft Sage `#DCE6DE`, Terracotta `#D96B43`, Honey Gold `#E2A84B`, Mint `#8ED1B9`, Warm Cream `#FAF6EC`.
6. `host_stat` IDs: `3`=uptime_ms, `4`=fps, `12`=RTC `(hour<<16)|(min<<8)|sec`.
7. Desktop OS (`DESKTOP.KEX`) state: `state[1]`=tick, `state[4]`=day/night (`0=dusk,1=day`), `state[5]`=wm_mode (`0=float,1=auto-tiling 2x2`). `DESKTOP.KEX` externs `host_fill_rect`, `host_draw_rect`, `host_draw_line`, `host_fill_circle`, `host_draw_char`, `host_draw_str`, `host_draw_int`.
"""


def _sanitize_ascii(text: str) -> str:
    reps = {
        "\u2014": "--", "\u2013": "-", "\u2018": "'", "\u2019": "'",
        "\u201c": '"', "\u201d": '"', "\u00d7": "x", "\u2026": "...",
        "\u00b2": "^2", "\u2192": "->", "\u2194": "<->", "\u2022": "-",
    }
    for k, v in reps.items():
        text = text.replace(k, v)
    return "".join(ch if (ch in ("\n", "\r", "\t") or 32 <= ord(ch) <= 126) else " " for ch in text)


class AgyTextOracle:
    """Pure text-in / text-out `agy acp --stdio` inference oracle (Gemini Neon High).

    Runs in an empty sandbox temp directory WITHOUT `--dangerously-skip-permissions`
    and actively cancels any host tool permission request — guaranteeing ZERO host
    filesystem or shell actions.
    """

    def __init__(self, model_id: str = DEFAULT_AGY_MODEL):
        self.model_id = model_id
        self.sandbox_dir = tempfile.TemporaryDirectory(prefix="krn_llm_empty_")
        self.proc: subprocess.Popen | None = None
        self.session_id: str | None = None
        self.next_id = 1
        self.lock = threading.Lock()
        self._init_lock = threading.Lock()
        self.pending: dict[int, queue.Queue] = {}
        self.cur_reply_chunks: list[str] = []
        self.primed = False

    def start(self) -> None:
        with self._init_lock:
            if self.proc is not None and self.proc.poll() is None and self.session_id is not None:
                return
            print(f"[llm-relay] Starting pure-text agy acp oracle (model={self.model_id}, host tools BLOCKED)...", flush=True)
            self.proc = subprocess.Popen(
                ["agy", "acp", "--stdio"],
                cwd=self.sandbox_dir.name,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            threading.Thread(target=self._read_stdout, daemon=True).start()
            threading.Thread(target=self._read_stderr, daemon=True).start()

            r1 = self._rpc("initialize", {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "karyon-uefi-llm-relay", "version": "3.0"},
            }, timeout=30.0)
            if "error" in r1:
                raise RuntimeError(f"ACP initialize failed: {r1['error']}")

            r2 = self._rpc("session/new", {"cwd": self.sandbox_dir.name, "mcpServers": []}, timeout=30.0)
            if "error" in r2 or "result" not in r2:
                raise RuntimeError(f"ACP session/new failed: {r2}")
            self.session_id = r2["result"]["sessionId"]

            r3 = self._rpc("session/set_model", {"sessionId": self.session_id, "modelId": self.model_id}, timeout=20.0)
            if "error" in r3:
                print(f"[llm-relay] Warning: set_model({self.model_id}) returned {r3['error']}", flush=True)
            print(f"[llm-relay] Ready! sessionId={self.session_id} model={self.model_id}", flush=True)

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for ln in self.proc.stderr:
            s = ln.strip()
            if s:
                print(f"[llm-relay:err] {s[:160]}", flush=True)

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for ln in self.proc.stdout:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if "id" in obj and "method" not in obj and obj["id"] in self.pending:
                self.pending[obj["id"]].put(obj)
            elif "id" in obj and obj.get("method") == "session/request_permission":
                # Strictly BLOCK any host tool invocation — all tools run inside UEFI!
                print("[llm-relay] Blocked host tool permission request (all tools run inside UEFI!)", flush=True)
                reply = {"jsonrpc": "2.0", "id": obj["id"], "result": {"outcome": {"outcome": "cancelled"}}}
                try:
                    assert self.proc and self.proc.stdin
                    self.proc.stdin.write(json.dumps(reply) + "\n")
                    self.proc.stdin.flush()
                except Exception:
                    pass
            elif obj.get("method") == "session/update":
                upd = obj.get("params", {}).get("update", {})
                if upd.get("sessionUpdate") == "agent_message_chunk":
                    txt = (upd.get("content") or {}).get("text", "")
                    if txt:
                        self.cur_reply_chunks.append(txt)

    def _rpc(self, method: str, params: dict[str, Any], timeout: float = 240.0) -> dict[str, Any]:
        assert self.proc and self.proc.stdin
        rid = self.next_id
        self.next_id += 1
        q: queue.Queue = queue.Queue()
        self.pending[rid] = q
        try:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n")
            self.proc.stdin.flush()
            return q.get(timeout=timeout)
        finally:
            self.pending.pop(rid, None)

    def ask(self, text: str, is_tool_result: bool = False, timeout: float = 240.0) -> str:
        with self.lock:
            self.start()
            self.cur_reply_chunks = []
            if not self.primed:
                full = IN_OS_LLM_SYSTEM_PROMPT + "\n\n## User Request from inside KaryonOS UEFI:\n" + text
                self.primed = True
            elif is_tool_result:
                full = (
                    "KaryonOS UEFI executed your native in-OS tool(s) and returned:\n"
                    + text
                    + "\nContinue with the next `TOOL:` directive(s) or finish with `FINAL: <summary>` (plain text only, NEVER call host tools)."
                )
            else:
                full = (
                    "New user request from inside running KaryonOS UEFI (respond ONLY with plain-text `TOOL:` / `FINAL:` directives, NEVER call host tools):\n"
                    + text
                )
            resp = self._rpc("session/prompt", {
                "sessionId": self.session_id,
                "prompt": [{"type": "text", "text": full}],
            }, timeout=timeout)
            if "error" in resp:
                return f"FINAL: LLM relay error: {resp['error']}"
            return "".join(self.cur_reply_chunks).strip() or "FINAL: Done!"

    def stop(self) -> None:
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None
        try:
            self.sandbox_dir.cleanup()
        except Exception:
            pass


class OpenAITextOracle:
    """Pure text-in / text-out OpenAI-compatible Chat Completions oracle (no host tools)."""

    def __init__(self, base_url: str, model: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.lock = threading.Lock()
        self.messages: list[dict[str, str]] = [{"role": "system", "content": IN_OS_LLM_SYSTEM_PROMPT}]

    def start(self) -> None:
        print(f"[llm-relay] Ready! OpenAI-compatible pure-text oracle ({self.model} @ {self.base_url})", flush=True)

    def ask(self, text: str, is_tool_result: bool = False, timeout: float = 180.0) -> str:
        with self.lock:
            if not self.api_key:
                return "FINAL: Missing API key. Set KARYON_API_KEY for the selected endpoint."
            content = (
                "KaryonOS UEFI executed your native in-OS tool(s) and returned:\n" + text
                + "\nContinue with the next `TOOL:` directive(s) or finish with `FINAL: <summary>`."
                if is_tool_result else text
            )
            self.messages.append({"role": "user", "content": content})
            payload = {"model": self.model, "messages": self.messages, "temperature": 0.2, "max_tokens": 8192}
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = (data["choices"][0]["message"].get("content") or "").strip()
            self.messages.append({"role": "assistant", "content": reply})
            return reply or "FINAL: Done!"

    def stop(self) -> None:
        pass


class Com3Bridge:
    """Thread-safe COM3 TCP bridge acting ONLY as a dumb LLM text relay for KaryonOS UEFI."""

    def __init__(self, host: str = "127.0.0.1", port: int = 5555, backend: str = DEFAULT_BACKEND):
        self.host = host
        self.port = port
        self.backend = backend
        self.sock: socket.socket | None = None
        self.io_lock = threading.Lock()
        self.req_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.rx_line_buf = bytearray()
        self.running = True
        self.acp: AgyTextOracle | OpenAITextOracle | None = None
        self.agent_runs_done = 0
        self.app_meta: dict[str, dict[str, int]] = {"calc": {"w": 232, "h": 296}}
        self.on_uefi_compile = None  # optional recorder burst callback
        self.last_faults: list[str] = []

    def _make_oracle(self) -> AgyTextOracle | OpenAITextOracle:
        if self.backend == "agy":
            return AgyTextOracle(DEFAULT_AGY_MODEL)
        # Never pass one provider's environment key to a different backend.
        base_url = os.environ.get("KARYON_API_BASE_URL")
        api_key = os.environ.get("KARYON_API_KEY")
        if not base_url and self.backend == "openai":
            base_url = "https://api.openai.com/v1"
            api_key = api_key or os.environ.get("OPENAI_API_KEY")
        elif not base_url:
            base_url = os.environ.get("KARYON_AGENT_BASE_URL")
            if not base_url:
                base_url = DEFAULT_BASE_URL
                api_key = api_key or os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("OPENCODE_API_KEY")
        model = os.environ.get("KARYON_MODEL") or (
            "gpt-4o" if self.backend == "openai" else DEFAULT_OPENCODE_MODEL
        )
        return OpenAITextOracle(base_url, model, api_key or "")

    def connect(self, timeout: float = 30.0) -> None:
        if self.backend == "agy":
            self.acp = self._make_oracle()
            def _bg_start():
                try:
                    assert self.acp is not None
                    self.acp.start()
                except FileNotFoundError:
                    print("[llm-relay] `agy` CLI not found in PATH; use --backend openai or --no-bridge.", flush=True)
                except Exception as e:
                    print(f"[llm-relay] ACP startup warning: {e}", flush=True)
            threading.Thread(target=_bg_start, daemon=True).start()
        elif self.backend in ("openai", "opencode"):
            self.acp = self._make_oracle()
            self.acp.start()
        deadline = time.time() + timeout
        while self.running and time.time() < deadline:
            try:
                s = socket.create_connection((self.host, self.port), timeout=3.0)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(0.05)
                self.sock = s
                print(f"[relay] Connected to Self-Hosted KaryonOS COM3 at {self.host}:{self.port}", flush=True)
                return
            except OSError:
                time.sleep(0.25)
        raise TimeoutError(f"Could not connect to QEMU COM3 at {self.host}:{self.port}")

    def stop(self) -> None:
        self.running = False
        if self.acp:
            self.acp.stop()

    def _consume_req_bytes(self, data: bytes) -> None:
        for b in data:
            if b == 10:
                line = self.rx_line_buf.decode("utf-8", errors="replace").strip()
                self.rx_line_buf.clear()
                if line.startswith("@REQ "):
                    try:
                        self.req_queue.put(json.loads(line[5:]))
                    except json.JSONDecodeError:
                        pass
            elif b != 13:
                self.rx_line_buf.append(b)
                if len(self.rx_line_buf) > 262144:
                    self.rx_line_buf.clear()

    def _recv_line_locked(self, timeout: float) -> str:
        assert self.sock is not None
        self.sock.settimeout(timeout)
        buf = bytearray()
        while len(buf) < 262144:
            ch = self.sock.recv(1)
            if not ch:
                break
            if ch == b"\n":
                line = buf.decode("utf-8", errors="replace").strip()
                if line.startswith("@REQ "):
                    try:
                        self.req_queue.put(json.loads(line[5:]))
                    except json.JSONDecodeError:
                        pass
                    buf.clear()
                    continue
                return line
            if ch != b"\r":
                buf.extend(ch)
        return buf.decode("utf-8", errors="replace").strip()

    def send_frame(self, magic: bytes, payload: bytes) -> str:
        assert len(magic) == 4
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        header = magic + struct.pack("<II", len(payload), crc)

        with self.io_lock:
            assert self.sock is not None
            rdy = ""
            for _ in range(5):
                self.sock.sendall(header)
                try:
                    rdy = self._recv_line_locked(0.8)
                    if rdy == "RDY":
                        break
                except socket.timeout:
                    continue
            if rdy != "RDY":
                self.sock.settimeout(0.05)
                return f"NO_RDY:{rdy}"

            self.sock.settimeout(15.0)
            pos = 0
            n = len(payload)
            while pos < n:
                chunk = payload[pos : pos + 14]
                self.sock.sendall(chunk)
                ack = self.sock.recv(1)
                if ack != b".":
                    self.sock.settimeout(0.05)
                    return f"CHUNK_ERR:{ack!r}@{pos}"
                pos += len(chunk)
            resp = self._recv_line_locked(10.0)
            self.sock.settimeout(0.05)
            return resp

    def send_kmsg(self, channel: int, text: str) -> str:
        max_len = 131072 if channel == 7 else 1900
        clean = _sanitize_ascii(text) if channel in (1, 4, 5, 7) else text
        raw = bytes([channel]) + clean.encode("ascii", errors="replace")[:max_len]
        return self.send_frame(b"KMSG", raw)

    def send_krnl(self, slot: int, kind: int, win_w: int, win_h: int, title: str, pe_bytes: bytes) -> str:
        t_bytes = title.encode("ascii", errors="replace")[:23].ljust(24, b"\x00")
        meta = struct.pack("<BBHHH24s", slot, kind, win_w, win_h, 0, t_bytes)
        return self.send_frame(b"KRNL", meta + pe_bytes)

    def reader_loop(self) -> None:
        while self.running:
            if not self.sock:
                time.sleep(0.1)
                continue
            with self.io_lock:
                try:
                    data = self.sock.recv(4096)
                    if data:
                        self._consume_req_bytes(data)
                except socket.timeout:
                    pass
                except OSError:
                    time.sleep(0.1)
            time.sleep(0.01)

    def _relay_llm_turn(self, text: str, is_tool_result: bool) -> None:
        tag = "tool->llm" if is_tool_result else "user->llm"
        print(f"[relay] {tag} ({len(text)}B): {text[:90].replace(chr(10), ' ')!r}", flush=True)
        if self.acp is None:
            self.acp = self._make_oracle()
        try:
            reply = self.acp.ask(text, is_tool_result=is_tool_result)
            print(f"[relay] llm->uefi ({len(reply)}B): {reply[:110].replace(chr(10), ' ')!r}", flush=True)
            if self.on_uefi_compile:
                self.on_uefi_compile()
            ack = self.send_kmsg(7, reply)
            if self.on_uefi_compile:
                self.on_uefi_compile()
            if ack != "ACK":
                print(f"[relay] Warning: KMSG(7) ack={ack}", flush=True)
        except Exception as e:
            print(f"[relay] LLM error: {e}", flush=True)
            self.send_kmsg(7, f"FINAL: LLM relay error: {e}")

    def handle_request(self, req: dict[str, Any]) -> None:
        op = req.get("op", "")
        a = req.get("a", "")
        b = req.get("b", "")
        if op == "llm_prompt":
            threading.Thread(target=self._relay_llm_turn, args=(a, False), daemon=True).start()
        elif op == "llm_tool":
            threading.Thread(target=self._relay_llm_turn, args=(a, True), daemon=True).start()
        elif op == "agent_done":
            print("[relay] UEFI reported agent_done!", flush=True)
            self.agent_runs_done += 1
        elif op == "app_meta":
            try:
                ws, hs = str(b).split("x", 1)
                self.app_meta[str(a).lower().strip()] = {"w": int(ws), "h": int(hs)}
            except Exception:
                pass
        elif op == "fault_report":
            self.last_faults.append(f"{a}: {b}")
            print(f"[relay] UEFI fault report: {a} -> {b}", flush=True)

    def serve_forever(self) -> None:
        threading.Thread(target=self.reader_loop, daemon=True).start()
        try:
            while self.running:
                try:
                    req = self.req_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                self.handle_request(req)
        except KeyboardInterrupt:
            self.stop()


def main() -> None:
    ap = argparse.ArgumentParser(description="Pure LLM Network Relay for Self-Hosted KaryonOS UEFI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--backend", choices=["agy", "openai", "opencode"], default=DEFAULT_BACKEND)
    args = ap.parse_args()

    br = Com3Bridge(args.host, args.port, backend=args.backend)
    br.connect(timeout=30.0)
    try:
        br.serve_forever()
    finally:
        br.stop()


if __name__ == "__main__":
    main()
