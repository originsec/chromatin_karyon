"""Offline checks for the distributed KaryonOS demo. No model or VM required."""

import gzip
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import host_bridge
import run_qemu


class DemoTests(unittest.TestCase):
    def test_image_contains_the_checked_in_modules(self):
        here = Path(__file__).resolve().parent
        image = gzip.decompress((here / "esp.img.gz").read_bytes())
        for module in [*here.glob("*.krn"), *here.glob("apps/*.krn")]:
            with self.subTest(module=module.name):
                self.assertIn(module.read_bytes(), image)

    def test_first_launch_creates_a_writable_disk_then_reuses_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            disk = root / "build" / "esp.img"
            (root / "esp.img.gz").write_bytes(gzip.compress(b"clean"))
            with (
                patch.object(run_qemu, "_HERE", root),
                patch("sys.argv", ["run_qemu.py", "--no-bridge"]),
                patch.object(run_qemu, "find_qemu_and_ovmf", return_value=("qemu", "ovmf")),
                patch.object(run_qemu.subprocess, "call", return_value=0) as launch,
                patch("builtins.print"),
            ):
                for content in (b"clean", b"patched"):
                    with self.assertRaises(SystemExit) as result:
                        run_qemu.main()
                    self.assertEqual(result.exception.code, 0)
                    self.assertIn(f"format=raw,file={disk}", launch.call_args.args[0])
                    self.assertEqual(disk.read_bytes(), content)
                    disk.write_bytes(b"patched")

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
