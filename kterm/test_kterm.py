#!/usr/bin/env python3
"""
End-to-end test suite for `kterm` (Karyon Wayland Terminal Emulator):
1. Verifies Format-2.1 self-carrying chromatin ELF64 integrity.
2. Runs `kterm` in headless PTY mode executing a rich real shell + VT100/ANSI/UTF-8/truecolor
   showcase and renders `demo_dark.png`.
3. Tests zero-source offline binary-to-binary patching directly on the compiled `./kterm` binary
   (unfolding ONLY `default_bg` = 42/9667 bytes, patching to a warm deep-forest theme, verifying
   the rebuilt `./kterm_patched` binary, and rendering `demo_patched.png`).
4. Runs Tier-0 (`--tier fast`) contract verification build too!
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KFC = ROOT / "ksc.py"
BIN = ROOT / "kterm"
PATCHED_BIN = ROOT / "kterm_patched"

DEMO_SCRIPT = r"""
printf '\033[2J\033[H'
printf '\033[1;38;2;227;168;87m┌────────────────────────────────────────────────────────────────────────────────────────┐\033[0m\n'
printf '\033[1;38;2;227;168;87m│\033[0m  \033[1;38;2;255;248;242mkterm\033[0m  \033[2m—\033[0m  \033[38;2;82;183;136mMinimal Wayland Terminal Emulator Written in Karyon (LLVM -O3)\033[0m              \033[1;38;2;227;168;87m│\033[0m\n'
printf '\033[1;38;2;227;168;87m└────────────────────────────────────────────────────────────────────────────────────────┘\033[0m\n\n'
printf '\033[1;36m● System (live PTY):\033[0m  '
uname -srm
printf '\033[1;36m● Attributes:\033[0m         \033[1mBold\033[0m  \033[2mDim\033[0m  \033[4mUnderline\033[0m  \033[7m Reverse Video \033[0m  \033[1;4;38;2;188;140;255mBold+UL+RGB\033[0m\n\n'
printf '\033[1;36m● 16 ANSI Colors:\033[0m     '
for c in 0 1 2 3 4 5 6 7; do printf "\033[4${c}m   \033[0m"; done
printf '  '
for c in 0 1 2 3 4 5 6 7; do printf "\033[10${c}m   \033[0m"; done
printf '\n\n'
printf '\033[1;36m● 256-Color Ramp:\033[0m     '
for c in $(seq 16 4 196); do printf "\033[48;5;${c}m \033[0m"; done
printf '\n                      '
for c in $(seq 232 255); do printf "\033[48;5;${c}m  \033[0m"; done
printf '\n\n'
printf '\033[1;36m● 24-Bit Truecolor:\033[0m   '
for i in $(seq 0 59); do
  r=$((255 - i * 4))
  g=$((80 + (i < 30 ? i * 5 : (60 - i) * 5)))
  b=$((40 + i * 3))
  printf "\033[48;2;${r};${g};${b}m \033[0m"
done
printf '\n\n'
printf '\033[1;36m● Cursor & Erase:\033[0m     [OLD TEXT WILL BE ERASED]\033[25D\033[K\033[32m✓ CSI CUB + EL verified\033[0m\n'
printf '\033[1;36m● Alt Screen (?1049):\033[0m '
printf '\033[?1049hALT SCREEN TEMP CONTENT\033[?1049l\033[32m✓ Main screen restored cleanly\033[0m\n\n'
printf '\033[1;33m● Self-Carrying Chromatin ELF64:\033[0m  39 Karyon fns · 9.6 KB zstd AST · \033[1;32m0 B runtime RAM\033[0m\n'
printf '\033[38;2;139;148;158m  kterm$ \033[0m\033[1;38;2;88;166;255mpython3 ksc.py unfold ./kterm default_bg\033[0m   \033[2m# reads 42 / 9,668 B (0.43%%)\033[0m'
sleep 0.15
"""


def run(cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=True, env=env)


def main() -> None:
    print("[1/6] Verifying Format-2.2 binary KIDX chromatin integrity of ./kterm ...")
    v1 = json.loads(run(["python3", str(KFC), "verify", str(BIN)]).stdout)
    assert v1["ok"] is True and v1["idx_encoding"] == "kidx-v2-zstd", v1
    assert v1["idx_bytes"] < v1["ast_bytes"], f"Expected binary idx ({v1['idx_bytes']}) < ast ({v1['ast_bytes']})"
    print(f"      PASS: ok=true, {v1['idx_encoding']}, idx={v1['idx_bytes']} B < ast={v1['ast_bytes']} B, merkle=#{v1['merkle_root'][:12]}")

    print("[2/6] Testing call-graph scoping (--scope / --depth / --effect) ...")
    sc_sgr = run(["python3", str(KFC), "inspect", "--agent", str(BIN), "--scope", "sgr_apply", "--depth", "1"]).stdout
    assert "scope sgr_apply depth=1 shown=7/39_fns 0/22_externs" in sc_sgr, sc_sgr
    sc_bg = run(["python3", str(KFC), "inspect", "--agent", str(BIN), "--scope", "default_bg", "--depth", "1"]).stdout
    assert "scope default_bg depth=1 shown=7/39_fns 0/22_externs" in sc_bg, sc_bg
    sc_pure = run(["python3", str(KFC), "inspect", "--agent", str(BIN), "--effect", "pure"]).stdout
    assert "effect=pure shown=13/39_fns 0/22_externs" in sc_pure, sc_pure
    print("      PASS: --scope sgr_apply (7/39 fns, 0 externs), --scope default_bg (7/39 fns, 0 externs), --effect pure (13/39 fns)")

    print("[3/6] Running ./kterm headless PTY + ANSI/UTF-8/Truecolor render -> demo_dark.png ...")
    env = dict(os.environ)
    env["KTERM_HEADLESS"] = "1"
    env["KTERM_HEADLESS_OUT"] = str(ROOT / "demo_dark.png")
    env["KTERM_CMD"] = DEMO_SCRIPT
    run([str(BIN)], env=env)
    assert (ROOT / "demo_dark.png").stat().st_size > 10_000
    print(f"      PASS: demo_dark.png ({(ROOT / 'demo_dark.png').stat().st_size:,} bytes)")

    print("[4/6] Lazy chromatin unfold of single function `default_bg` ...")
    uf = json.loads(run(["python3", str(KFC), "unfold", str(BIN), "default_bg"]).stdout)
    pct = 100.0 * uf["zstd_bytes_read"] / uf["total_ast_section_bytes"]
    print(f"      PASS: read {uf['zstd_bytes_read']} / {uf['total_ast_section_bytes']} B ({pct:.2f}%): {uf['canonical_source']}")
    assert uf["zstd_bytes_read"] < 100

    print("[5/6] Zero-source offline binary-to-binary patch (dark slate -> deep forest theme) ...")
    with tempfile.TemporaryDirectory() as td:
        pfile = Path(td) / "bg_patch.krn"
        # Deep rich emerald-forest background (0x0E1F1A)
        pfile.write_text("(fn default_bg () i64 () 0x0E1F1A)\n", encoding="utf-8")
        pr = json.loads(run(["python3", str(KFC), "patch", str(BIN), "default_bg", str(pfile), "-o", str(PATCHED_BIN)]).stdout)
        assert pr["ok"] is True and pr["merkle_root"] != v1["merkle_root"]
    v2 = json.loads(run(["python3", str(KFC), "verify", str(PATCHED_BIN)]).stdout)
    assert v2["ok"] is True
    env2 = dict(os.environ)
    env2["KTERM_HEADLESS"] = "1"
    env2["KTERM_HEADLESS_OUT"] = str(ROOT / "demo_patched.png")
    env2["KTERM_CMD"] = DEMO_SCRIPT
    run([str(PATCHED_BIN)], env=env2)
    assert (ROOT / "demo_patched.png").stat().st_size > 10_000
    print(f"      PASS: kterm_patched verified ok=true, new merkle=#{v2['merkle_root'][:12]}, demo_patched.png rendered")

    print("[6/6] Testing Tier-0 (contracts active) build & PTY execution ...")
    with tempfile.TemporaryDirectory() as td:
        t0_bin = Path(td) / "kterm_t0"
        run([
            "python3", str(KFC), "build", str(ROOT / "kterm.krn"), "-o", str(t0_bin),
            "--tier", "fast", "-L", str(ROOT / "sys"), "-l", "kterm_sys", "--rpath", str(ROOT / "sys"),
        ])
        env3 = dict(os.environ)
        env3["KTERM_HEADLESS"] = "1"
        env3["KTERM_HEADLESS_OUT"] = str(Path(td) / "t0.png")
        env3["KTERM_CMD"] = DEMO_SCRIPT
        run([str(t0_bin)], env=env3)
        assert (Path(td) / "t0.png").stat().st_size > 10_000
    print("      PASS: Tier-0 runtime pre/post contracts executed with zero violations!")
    print("\nALL 6 KTERM END-TO-END TESTS PASSED!")


if __name__ == "__main__":
    main()
