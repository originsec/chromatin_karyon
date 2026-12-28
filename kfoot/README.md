# `kfoot` — A Foot-Inspired Wayland Terminal Emulator Written in Karyon

`kfoot` is a real, working Linux/Wayland terminal emulator (inspired by [`foot`](https://codeberg.org/dnkl/foot)) written in **Karyon** and compiled to a **71.6 KB** Format-`2.2-sys` **Self-Carrying Chromatin ELF64** executable (`kfoot`).

## Architecture & Effect Isolation

- **[`kfoot.krn`](kfoot.krn)** (~880 lines, **39 functions**, **22 externs**): 100% of the terminal emulator logic lives in Karyon, statically separated by effect sets:
  - **Pure `()` (13 functions):** Theme colors (`default_fg`, `default_bg`, `cursor_rgb`), 16-color ANSI palette, 256-color xterm cube + grayscale ramp, dim RGB, antialiased alpha channel blending (`blend_chan`), cell packing, CSI param defaults.
  - **Memory-only `(write)` (20 functions — zero OS/Wayland/PTY/heap access):** Cell grid, 512-line scrollback ring buffer, alternate screen buffer (`?1049h`/`?1049l`), dirty-row tracking, full UTF-8 multi-byte decoder, VT100/xterm/CSI/OSC/ESC state machine, SGR attributes (bold, dim, underline, reverse, 16-color, 256-color, 24-bit truecolor), and antialiased XRGB8888 pixel rasterizer (`render_cell`).
  - **Platform boundary `(sys)` (6 functions):** `render_frame`, `send3`/`send4`, `handle_key_event` (XKB keysym/Ctrl/Alt/Shift+PgUp/PgDn scrollback encoding), `term_resize`, and `main` (`(alloc sys write)`).
- **[`sys/kfoot_sys.c`](sys/kfoot_sys.c) → `sys/libkfoot_sys.so`** (48 KB): Thin C-ABI shim handling only Wayland (`wayland-client` + `xdg-shell` + `wl_shm` memfd), `xkbcommon` keymaps & repeat, FreeType2 + Fontconfig glyph alpha rasterization/caching, Linux `forkpty`/`TIOCSWINSZ`/`poll`, and headless PNG export. Zero VT100 parsing, zero cell state, zero color blending.
- **[`kfc.py`](kfc.py)**: Format-`2.2-sys` Karyon systems compiler extending Karyon with `buf_i64`, `cstr`, C-ABI `(extern ...)`, `(sys)` effect, bitwise `i64` ops (`band`, `bor`, `bxor`, `shl`, `shr`, `ashr`, `bnot`), compact binary + `zstd -12` `.karyon.idx` (`KIDX` v2: **2,868 B** vs. **16,260 B** equivalent JSON, **5.67× smaller**), call-graph-scoped inspection (`--scope <symbol> --depth <N>`, `--effect <eff>`), and `link_flags` persistence in `.karyon.prov` so offline binary-to-binary `patch` rebuilds dynamically linked executables with zero extra flags.

## Build & Run

```bash
# 1. Build the thin Wayland/FreeType/PTY shim
cd sys
wayland-scanner client-header /usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml xdg-shell-client-protocol.h
wayland-scanner private-code  /usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml xdg-shell-protocol.c
clang -O2 -fPIC -shared -Wall -Wextra -I. \
  $(pkg-config --cflags wayland-client xkbcommon freetype2 fontconfig libpng) \
  kfoot_sys.c xdg-shell-protocol.c \
  $(pkg-config --libs wayland-client xkbcommon freetype2 fontconfig libpng) \
  -lutil -o libkfoot_sys.so
cd ..

# 2. Compile kfoot.krn -> Format-2.1 self-carrying chromatin ELF64 binary
python3 kfc.py build kfoot.krn -o kfoot -L sys -l kfoot_sys --rpath "$PWD/sys"

# 3. Launch live on Wayland / Hyprland!
./kfoot
```

## Self-Carrying Chromatin Operations (Zero Source Files Needed)

```bash
# Verify SHF_ALLOC==0, alloc_sections_sha256, single-frame zstd partition, and Merkle root
python3 kfc.py verify ./kfoot

# Inspect all 39 function signatures, effect sets, contracts & hashes (reads 0 bytes of .text)
python3 kfc.py inspect --agent ./kfoot

# Scope inspection to a 1-hop call-graph neighborhood (7/39 fns, 0/22 externs, 478 BPE tokens)
python3 kfc.py inspect --agent ./kfoot --scope sgr_apply --depth 1

# List only strictly pure () functions (13/39 fns)
python3 kfc.py inspect --agent ./kfoot --effect pure

# Lazily unfold ONE function out of 39 (reads 42 / 9,667 compressed bytes = 0.43%)
python3 kfc.py unfold ./kfoot default_bg

# Offline binary-to-binary theme patch directly on the compiled ELF64 executable
printf '(fn default_bg () i64 () 0x0E1F1A)\n' > bg_patch.krn
python3 kfc.py patch ./kfoot default_bg bg_patch.krn -o ./kfoot_patched
python3 kfc.py verify ./kfoot_patched
./kfoot_patched
```

## Automated Verification

```bash
python3 test_kfoot.py
```

Runs 5 end-to-end checks: chromatin verification, live PTY + ANSI/UTF-8/256-color/24-bit truecolor headless rendering (`demo_dark.png`), lazy single-slice unfolding (`42 / 9,667 B`), zero-source offline theme patching (`demo_patched.png`), and Tier-0 (`--tier fast`) runtime `pre`/`post` contract checking.
