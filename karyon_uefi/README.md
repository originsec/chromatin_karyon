# KaryonOS

Matthew Palma built this experimental x86-64 UEFI desktop to see how much
of a running system you can change from inside it. Open the editor, change a
function in the desktop, window manager or an app, and see the result
without rebooting. The live AST viewer can trace the calculator, the kernel, or even
its own code.

![KaryonOS showing the updated calculator, its live AST, and the display color function unfolded from CALC.KEX](desktop.png)

## Boot in QEMU

Install Python 3.10 or newer, QEMU with a graphical display, and OVMF firmware.

- On Debian or Ubuntu, run `sudo apt install qemu-system-x86 qemu-system-gui ovmf`.
- On Arch, run `sudo pacman -S qemu-system-x86 qemu-ui-sdl edk2-ovmf`.
  You can also use `qemu-ui-gtk`.
- On macOS, run `brew install qemu`.
- On Windows, install QEMU and make sure its directory is on your path.

From the repository root, run

```sh
cd karyon_uefi
python3 run_qemu.py --no-bridge
```

On Windows you can use `py` in place of `python3`. If the launcher cannot
locate the firmware, pass `--ovmf /path/to/OVMF_CODE.fd` or set `KARYON_OVMF`.

The default VirtIO tablet lets you click and drag at the position shown
in the window. To check it, click the calculator’s `7`, `8` and `9` keys.
If the pointer stays at the center, update OVMF. For firmware that only
supports a USB tablet, try `--tablet usb`.

To exit, close the QEMU window. If SDL has captured your keyboard and
mouse, press **Ctrl+Alt+G** to release them first. You can also press
**Ctrl+C** in the terminal that launched the VM. Apply any edits you
want to keep and wait for the `[KEX] saved` message before exiting.

On Linux the launcher checks `qemu-system-x86_64 -display help` for GTK or SDL.
If neither is installed, it also checks for a matching local SDL module in
`$XDG_DATA_HOME/karyon-uefi/qemu/lib/qemu/` (by default
`~/.local/share/karyon-uefi/qemu/lib/qemu/`) and its dependencies in the
parent `lib/` directory. It uses these paths only for QEMU and only after
a second probe confirms SDL works. Use `--headless` to run without a window.

The first run unpacks [esp.img.gz](esp.img.gz) to a writable
`build/esp.img`. Further runs reuse that disk, including any changes you
saved in the guest. If an older installation has a disk containing loose
source files, the launcher preserves it and uses `build/esp-kex.img` for
the new desktop. To start fresh, shut down QEMU and move the working image
aside. You can also pass `--esp` to boot a specific image.

## Try it offline

1. Press **F4** to open the AST viewer. Select **CALC** and click
   `4`, `2`, `+`, `8`, and `=` in the calculator. The viewer highlights
   the expressions that executed. Select **SELF** to trace the viewer.
2. Press **F2** to open the Chromatin editor. In the **OS** tab, select
   `theme_sky_top`. Press **Left** once to move before the closing
   parenthesis. Backspace over the six hex digits and type `992211`.
   The function should read
   `(fn theme_sky_top () i64 () 0x992211)`.
3. Click **APPLY PATCH**. The sky turns red and the calculator still shows
   `50`. Restart QEMU with the same disk to see the new color again.

Click in the source to position the caret, or use the **arrow keys**.
Up and Down follow wrapped lines and remember your column across short
lines. **Home** and **End** jump to the ends of the visible line.
**Backspace** removes the character before the caret and **Delete**
removes the one after it. **Page Up** and **Page Down** scroll the
function list without changing the draft.

**F1** focuses the agent and **F3** focuses the calculator. To try tiling,
open the editor's **OS** tab, scroll the function list with **Page Down**
and replace the body of `wm_mode` with `1`. The **KRN** tab lets you edit
the window manager itself.

Click **APPS >** to unfold the calculator’s first function,
`calc_lcd_bg`. Change the last six digits to `331122` and apply the patch.
The display changes color and keeps its value. Click the same button again
to cycle through the other apps, including the editor itself. The editor
keeps its own draft while the agent works. If the agent changes the same
function, reselect it before applying another edit.

## What boots

The [image](esp.img.gz) ships eight files. UEFI starts
`EFI/BOOT/BOOTX64.EFI`, a small C supervisor. It loads the kernel,
desktop and five apps from `EFI/KARYON/*.KEX`. Each executable carries its
own native x86-64 code, function index, compressed source and provenance.
The `.krn` files in this repository are build inputs. None are on the
guest disk, and the guest never reads a host source directory.

The [loader](uefi/kex.h) checks the runtime and index, resolves symbolic
references to the host API, strings, trace counters and loop budget, and
starts the native entry points. A normal boot skips every source frame
and never calls the compiler. The AST viewer uses trace records and
live counters to highlight expressions as they run.

**Unfolding a function** reads a single byte range from the executable.
For example, `calc_lcd_bg` has its own Zstandard frame in `CALC.KEX`.
The editor checks the recovered bytes against that function’s SHA-256
digest before displaying them.

**Applying a patch** reconstructs just the affected module in memory. The
[in-guest compiler](uefi/krn_compiler.h) builds a replacement executable
and checks that it can recover the edited source exactly. The guest tries
the new code with the existing state. After ten successful frames the
[save routine](uefi/kex_esp.h) writes and checks a temporary executable,
then renames it into place. A failed save restores the previous code.
Only code changes persist across reboots. A newly created app also saves
its title and dimensions in its own `.KEX`. The desktop discovers these
apps on the next boot. There are three extra slots, with filenames of
one to eight ASCII letters, digits or underscores.

| Authoring source | Role |
| --- | --- |
| [kernel.krn](kernel.krn) | Window placement, input, compositing and the cursor |
| [desktop.krn](desktop.krn) | Desktop, theme and tiling policy |
| [apps/editor.krn](apps/editor.krn) | Function selection, unfolding and live edits |
| [apps/astview.krn](apps/astview.krn) | Module, function and list views of execution |
| [apps/calc.krn](apps/calc.krn) and [apps/shader.krn](apps/shader.krn) | Calculator and plasma animation |
| [apps/agent.krn](apps/agent.krn) | Chat UI, tool selection and patch requests |

## Inspect a container on the host

[The independent reader](kex.py) works with a bundled disk, an unpacked
disk or a single `.KEX` file. Python 3.14 includes Zstandard support.
On earlier versions, install the `zstd` command to unfold or verify source.

```sh
python3 kex.py esp.img.gz --verify
python3 kex.py esp.img.gz calc --index
python3 kex.py esp.img.gz calc --unfold calc_lcd_bg
python3 kex.py esp.img.gz calc --source
```

Replace `esp.img.gz` with the working image after shutting down QEMU to
inspect your edits. The index shows function signatures, hash prefixes
and calls. You can pass a unique hash prefix to `--unfold`.

The [KEX layout](uefi/kex_format.h) adapts the
[Chromatin specification](../CONTAINER_SPEC.md) to the UEFI supervisor.
A KEX file runs inside KaryonOS. Only the supervisor is a PE/EFI program.

| Region | Contents |
| --- | --- |
| Header, `.text`, `.rodata` | Architecture, window metadata, native instructions and constants |
| `.reloc`, `.trace` | Fixups for zeroed address fields and the AST layout |
| `.idx` | KIDX table with code offsets, signatures, effects, calls, source ranges and digests |
| `.ast` | One [Zstandard frame](https://www.rfc-editor.org/rfc/rfc8878.html) per function and one for the remaining bytes, including comments and declarations |
| `.prov` | JSON with build metadata, module root and hashes of the runtime, index, source and frames |

The [freestanding codec](uefi/kex_zstd.h) emits a single block per frame
and accepts the subset it writes. Standard Zstandard decoders can read
the frames. These executables are unsigned. Their hashes detect damage
but cannot authenticate a publisher. Boot images only from sources you trust.

## Optional agent

The editor and AST viewer work offline. To ask the agent for a change,
choose a backend and start the VM with the [host relay](host_bridge.py)
enabled. The guest has no network adapter. The relay reads prompts and
tool results, including unfolded source, over the VM’s serial connection
and forwards them to the configured model. Model replies can change code
in the guest. Use a disposable copy of the disk for experiments.

- With a configured Antigravity CLI (`agy`), run `python3 run_qemu.py`.
- For OpenAI, set `OPENAI_API_KEY` and run `python3 run_qemu.py --backend openai`.
- For OpenCode, set `OPENCODE_GO_API_KEY` or `OPENCODE_API_KEY` and run
  `python3 run_qemu.py --backend opencode`.
- For another OpenAI-compatible endpoint, set `KARYON_API_BASE_URL`,
  `KARYON_MODEL` and `KARYON_API_KEY`, then use `--backend openai`.
  An explicit `KARYON_API_KEY` takes precedence for the selected API
  endpoint. Custom URLs require their own explicit key.

Try entering `42` in the calculator, then asking the agent to show the
current value in hexadecimal under the decimal display.

## Rebuild from source

Install Zig and LLVM's `lld` on your path, or set `ZIG_EXE` and `LLD_EXE`
to their full paths. The compressed image was built on Linux with Zig
0.17.0 and LLD 22.1.8 and tested with QEMU 11.1.3.

**Building replaces the working image.** Shut down the VM and save any
changes you want to keep before running these commands in `karyon_uefi/`.

```sh
python3 build_all.py
python3 run_qemu.py --no-bridge
```

[build_all.py](build_all.py) builds the supervisor and [host packer](kex_pack.c)
with the same Karyon compiler. The packer checks the read ranges used by
the loader and unfolds every function before [mk_esp.py](mk_esp.py) builds
the disk. To refresh the distribution image, run
`gzip -9n -c build/esp.img > esp.img.gz` on a fresh build before booting it.
Use the output path printed by the builder if it differs.

Run `python3 test_demo.py` to verify the distributed disk, recover every
source file, test damaged frames and check launcher behavior. Run
`python3 test_boot.py` to exercise the editor and agent in two headless
QEMU boots using a temporary disk. The test sends absolute pointer events
through the emulated tablet over QMP and feeds scripted replies into
the guest agent over COM3. It needs no API keys and contacts no model.
Pass `--artifacts /path/to/new-directory` to keep the disk, serial logs and
screenshots, or `--image build/esp.img` to test a fresh local build.
