# KaryonOS

Matthew Palma built this experimental x86-64 UEFI desktop to see how much
of a running system you can change from inside it. Open the editor, change a
function in the desktop or window manager, and see the result without
rebooting. The live AST viewer can trace the calculator, the kernel, or even
its own code.

![KaryonOS with the calculator still showing 50 after a live change to the sky color, alongside the AST viewer and editor](desktop.png)

## Boot in QEMU

Install Python 3.10 or newer, `qemu-system-x86_64`, and OVMF firmware.
On Debian or Ubuntu, the QEMU and firmware packages are `qemu-system-x86`
and `ovmf`. On macOS, `brew install qemu` supplies both. On Windows, install
QEMU and make sure its directory is on your path.

From the repository root, run

```sh
cd karyon_uefi
python3 run_qemu.py --no-bridge
```

On Windows you can use `py` in place of `python3`. If the launcher cannot
locate the firmware, pass `--ovmf /path/to/OVMF_CODE.fd` or set `KARYON_OVMF`.

The first run unpacks [esp.img.gz](esp.img.gz) to a writable
`build/esp.img`. Further runs reuse that disk, including any changes you
saved in the guest. To start fresh, shut down QEMU and move the working
image aside. You can also pass `--esp` to boot a different image.

## Try it offline

1. Press **F4** to open the AST viewer. Select **CALC** and click
   `4`, `2`, `+`, `8`, and `=` in the calculator. The viewer highlights
   the expressions that executed. Select **SELF** to trace the viewer.
2. Press **F2** to open the Chromatin editor. In the **OS** tab, select
   `theme_sky_top`. Backspace over the six hex digits and the closing
   parenthesis, then type `992211)`. The function should read
   `(fn theme_sky_top () i64 () 0x992211)`.
3. Click **APPLY PATCH**. The sky turns red and the calculator still shows
   `50`. Restart QEMU with the same disk to see the new color again.

**F1** focuses the agent and **F3** focuses the calculator. To try tiling,
open the editor's **OS** tab, scroll the function list with the arrow keys
and replace the body of `wm_mode` with `1`. The **KRN** tab lets you edit
the window manager itself.

## How it works

The FAT32 boot image contains the UEFI supervisor in `\EFI\BOOT` and
seven Karyon source files under `\EFI\KARYON`. The [in-guest compiler](uefi/krn_compiler.h)
compiles each module to native x86-64 code as it loads. The running
`KrnModule` holds the machine code, a copy of the source, and a table of
function names, signatures, source ranges and hashes. The AST viewer uses
trace data recorded by the generated code.

This demo implements the Chromatin operations in memory. When you unfold
a function, `krnc_unfold_fn` reads its byte range from the module's source
buffer. When you apply a patch, the [supervisor](uefi/supervisor.c)
recompiles the affected module, switches to the new code, and writes the
edited `.KRN` file to the guest disk. This path uses uncompressed source
inside the guest and needs no source checkout on the host.

| Source | Role |
| --- | --- |
| [kernel.krn](kernel.krn) | Window placement, input, compositing and the cursor |
| [desktop.krn](desktop.krn) | Desktop, theme and tiling policy |
| [apps/editor.krn](apps/editor.krn) | Function selection, unfolding and live edits |
| [apps/astview.krn](apps/astview.krn) | Module, function and list views of execution |
| [apps/calc.krn](apps/calc.krn) and [apps/shader.krn](apps/shader.krn) | Calculator and plasma animation |
| [apps/agent.krn](apps/agent.krn) | Chat UI, tool selection and patch requests |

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

[build_all.py](build_all.py) compiles `BOOTX64.EFI` and calls
[mk_esp.py](mk_esp.py) to pack it with the Karyon modules. To refresh the
distribution image, run `gzip -9n -c build/esp.img > esp.img.gz` immediately
after building, before booting the disk.

Run `python3 test_demo.py` to check the packaged source, disk reuse and
API key selection offline.
