"""Offline checks for the distributed KaryonOS demo. No model or VM required."""

import gzip
import os
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

import host_bridge
import kex
import mk_esp
import run_qemu


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.here = Path(__file__).resolve().parent
        cls.disk = gzip.decompress((cls.here / "esp.img.gz").read_bytes())
        cls.files = kex.esp_files(cls.disk)

    def test_disk_contains_only_bootloader_and_executables(self):
        expected = {f"EFI/KARYON/{stem.upper()}.KEX" for stem in mk_esp.MODULES}
        self.assertEqual(set(self.files), expected | {"EFI/BOOT/BOOTX64.EFI"})
        self.assertEqual(self.files["EFI/BOOT/BOOTX64.EFI"].read(0, 2), b"MZ")

    def test_modules_recover_the_checked_in_sources_exactly(self):
        for stem in mk_esp.MODULES:
            with self.subTest(module=stem):
                kind = {"desktop": 0, "kernel": 2}.get(stem, 1)
                folder = self.here / "apps" if kind == 1 else self.here
                src = (folder / f"{stem}.krn").read_bytes()
                module = kex.Kex(self.files[f"EFI/KARYON/{stem.upper()}.KEX"])
                self.assertEqual(module.kind, kind)
                self.assertGreater(module.relocs, 0)
                self.assertLess(module.ast_size, len(src))
                self.assertEqual(module.verify(), src)
                self.assertNotIn(src, self.disk)
                for name, fn in module.functions.items():
                    part = fn.source
                    raw = module.unfold(name)
                    self.assertTrue(raw.startswith(f"(fn {name} ".encode()))
                    self.assertEqual(raw, src[fn.src_off : fn.src_off + part.raw_size])

    def test_inspection_skips_code_and_unfold_reads_exactly_one_frame(self):
        file = self.files["EFI/KARYON/CALC.KEX"]
        with patch.object(file, "read", wraps=file.read) as read:
            module = kex.Kex(file)
            for entry in read.call_args_list:
                offset, size = entry.args
                self.assertTrue(offset + size <= kex.HEADER.size or
                                module.idx_start <= offset < offset + size <= module.ast_start or
                                offset >= module.ast_start + module.ast_size)
            read.reset_mock()
            fn = module.functions["calc_lcd_bg"].source
            raw = module.unfold(kex.string(fn.digest)[:12])
            self.assertTrue(raw.startswith(b"(fn calc_lcd_bg "))
            read.assert_called_once_with(module.ast_start + fn.offset, fn.length)

    def test_damage_to_one_frame_does_not_prevent_unfolding_another(self):
        file = self.files["EFI/KARYON/CALC.KEX"]
        module = kex.Kex(file)
        bad = bytearray(file.read())
        fn = module.functions["calc_lcd_bg"].source
        bad[module.ast_start + fn.offset] ^= 1
        damaged = kex.Kex(kex.File.direct(bytes(bad)))
        self.assertEqual(damaged.unfold("calc_lcd_fg"), module.unfold("calc_lcd_fg"))
        with self.assertRaisesRegex(ValueError, "frame"):
            damaged.unfold("calc_lcd_bg")
        with self.assertRaisesRegex(ValueError, "section digest"):
            damaged.verify()

    def test_runtime_and_index_damage(self):
        file = self.files["EFI/KARYON/CALC.KEX"]
        for offset in (kex.HEADER.size, kex.Kex(file).idx_start):
            with self.subTest(offset=offset):
                bad = bytearray(file.read())
                bad[offset] ^= 1
                with self.assertRaisesRegex(ValueError, "digest"):
                    kex.Kex(kex.File.direct(bytes(bad))).verify()

    def test_default_disk_preserves_a_pre_kex_installation(self):
        with tempfile.TemporaryDirectory() as temp, patch("builtins.print"):
            root = Path(temp)
            legacy = self.disk.replace(b"KERNEL  KEX", b"KERNEL  KRN", 1)
            disk = root / "esp.img"
            with disk.open("wb") as f:
                f.write(legacy.rstrip(b"\0"))
                f.truncate(len(legacy))
            self.assertEqual(mk_esp.working_image(root), root / "esp-kex.img")
            self.assertEqual(disk.read_bytes(), legacy)

    def test_first_launch_creates_a_writable_disk_then_reuses_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            disk = root / "build" / "esp.img"
            (root / "esp.img.gz").write_bytes(gzip.compress(b"clean"))
            with (
                patch.object(run_qemu, "_HERE", root),
                patch("sys.argv", ["run_qemu.py", "--no-bridge", "--headless"]),
                patch.object(run_qemu, "find_qemu_and_ovmf", return_value=("qemu", "ovmf")),
                patch.object(run_qemu.subprocess, "call", return_value=0) as launch,
                patch("builtins.print"),
            ):
                for content in (b"clean", b"patched"):
                    with self.assertRaises(SystemExit) as result:
                        run_qemu.main()
                    self.assertEqual(result.exception.code, 0)
                    command = launch.call_args.args[0]
                    self.assertIn(f"format=raw,file={disk}", command)
                    self.assertIn("virtio-tablet-pci", command)
                    self.assertEqual(command[-2:], ["-display", "none"])
                    self.assertEqual(disk.read_bytes(), content)
                    disk.write_bytes(b"patched")

    def test_native_display_and_headless_skip_probing(self):
        with patch.object(run_qemu.subprocess, "run") as probe:
            with patch("sys.platform", "linux"):
                self.assertEqual(run_qemu.display_options(Path("qemu"), True), (["-display", "none"], None))
            for platform in ("darwin", "win32"):
                with patch("sys.platform", platform):
                    self.assertEqual(run_qemu.display_options(Path("qemu"), False), ([], None))
            probe.assert_not_called()

    def test_linux_prefers_installed_window_backends(self):
        for backends, choice in (("none\nsdl\ngtk", "gtk"), ("none\nsdl", "sdl")):
            with (
                self.subTest(backends=backends),
                patch("sys.platform", "linux"),
                patch.object(run_qemu.subprocess, "run", return_value=CompletedProcess([], 0, backends, "")) as probe,
            ):
                args, env = run_qemu.display_options(Path("qemu"), False)
                self.assertEqual(args, ["-display", f"{choice},gl=off"])
                self.assertIsNone(env)
                probe.assert_called_once()

    def test_local_sdl_must_load_and_only_changes_the_qemu_environment(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("sys.platform", "linux"),
            patch.dict(os.environ, {"XDG_DATA_HOME": temp, "LD_LIBRARY_PATH": "/prior"}, clear=True),
            patch.object(run_qemu.subprocess, "run") as probe,
        ):
            lib = Path(temp) / "karyon-uefi" / "qemu" / "lib"
            (lib / "qemu").mkdir(parents=True)
            (lib / "qemu" / "ui-sdl.so").touch()
            none = CompletedProcess([], 0, "none\n", "")
            sdl = CompletedProcess([], 0, "none\nsdl\n", "")
            probe.side_effect = [none, sdl]
            args, env = run_qemu.display_options(Path("qemu"), False)
            self.assertEqual(args, ["-display", "sdl,gl=off"])
            self.assertEqual(probe.call_args.kwargs["env"], env)
            self.assertEqual(env["QEMU_MODULE_DIR"], str(lib / "qemu"))
            self.assertEqual(env["LD_LIBRARY_PATH"], str(lib) + os.pathsep + "/prior")
            self.assertNotIn("QEMU_MODULE_DIR", os.environ)
            self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/prior")
            probe.side_effect = [none, none]
            with self.assertRaisesRegex(RuntimeError, "qemu-ui-sdl.*qemu-system-gui.*--headless"):
                run_qemu.display_options(Path("qemu"), False)

    def test_automatic_keys_are_scoped_to_their_backend(self):
        cases = [
            ("openai", {"OPENAI_API_KEY": "a"}, "a"),
            ("opencode", {"OPENCODE_API_KEY": "b"}, "b"),
            ("openai", {"OPENCODE_API_KEY": "b"}, ""),
            ("opencode", {"OPENAI_API_KEY": "a"}, ""),
            ("openai", {"OPENAI_API_KEY": "a", "KARYON_API_BASE_URL": "https://example.org"}, ""),
            ("opencode", {"OPENCODE_API_KEY": "b", "KARYON_AGENT_BASE_URL": "https://example.org"}, ""),
            ("opencode", {"OPENCODE_API_KEY": "b", "KARYON_API_KEY": "c"}, "c"),
        ]
        for backend, env, expected in cases:
            with self.subTest(backend=backend, env=env), patch.dict(os.environ, env, clear=True):
                relay = host_bridge.Com3Bridge(backend=backend)
                self.assertEqual(relay._make_oracle().api_key, expected)


if __name__ == "__main__":
    unittest.main()
