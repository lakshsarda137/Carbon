#!/usr/bin/env python3
"""Focused tests for the macOS application packaging boundary."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import package


class DmgPackagingTests(unittest.TestCase):
    def test_site_package_source_preserves_site_packages_root(self) -> None:
        package_path = "/runtime/lib/python3.11/site-packages/AppKit/__init__.py"
        module_path = "/runtime/lib/python3.11/site-packages/example.py"

        self.assertEqual(
            package.site_package_source(package_path),
            ("AppKit", Path("/runtime/lib/python3.11/site-packages/AppKit")),
        )
        self.assertEqual(
            package.site_package_source(module_path),
            ("example", Path("/runtime/lib/python3.11/site-packages/example.py")),
        )

    def test_embed_interpreter_supports_static_python(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source-python"
            source.write_text("static interpreter")
            source.chmod(0o755)
            macos = root / "Switch.app/Contents/MacOS"
            macos.mkdir(parents=True)

            with (
                patch("package.interpreter_binary", return_value=source),
                patch("package.dylib_path", return_value=None),
                patch("package.run") as run,
            ):
                package.embed_interpreter(macos)

            target = macos / "python3"
            self.assertEqual(target.read_text(), "static interpreter")
            self.assertTrue(target.stat().st_mode & 0o111)
            self.assertFalse((macos / "Python").exists())
            run.assert_not_called()

    def test_create_dmg_stages_app_and_applications_link(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / "Switch.app"
            executable = app / "Contents/MacOS/Switch"
            executable.parent.mkdir(parents=True)
            executable.write_text("fixture")
            output = root / "dist/Switch.dmg"

            def inspect_hdiutil(command, *, capture_output, text):
                self.assertEqual(command[0:2], ["/usr/bin/hdiutil", "create"])
                self.assertIn("-srcfolder", command)
                self.assertEqual(Path(command[-1]), output.resolve())
                source = Path(command[command.index("-srcfolder") + 1])
                self.assertEqual(
                    (source / "Switch.app/Contents/MacOS/Switch").read_text(),
                    "fixture",
                )
                applications = source / "Applications"
                self.assertTrue(applications.is_symlink())
                self.assertEqual(applications.readlink(), Path("/Applications"))
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("package.subprocess.run", side_effect=inspect_hdiutil):
                result = package.create_dmg(app, output)

            self.assertEqual(result, output.resolve())

    def test_main_dmg_option_creates_default_disk_image(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary) / "build"
            app = prefix / "Switch.app"
            executable = app / "Contents/MacOS/Switch"
            executable.parent.mkdir(parents=True)
            executable.write_text("fixture")
            expected_dmg = prefix / "Switch.dmg"

            with (
                patch("package.build", return_value=app),
                patch("package.create_dmg", return_value=expected_dmg) as create,
            ):
                result = package.main(
                    ["--prefix", str(prefix), "--no-register", "--dmg"]
                )

            self.assertEqual(result, 0)
            create.assert_called_once_with(app, expected_dmg)

    def test_main_dmg_output_implies_disk_image(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "build"
            app = prefix / "Switch.app"
            executable = app / "Contents/MacOS/Switch"
            executable.parent.mkdir(parents=True)
            executable.write_text("fixture")
            output = root / "release/Switch-test.dmg"

            with (
                patch("package.build", return_value=app),
                patch("package.create_dmg", return_value=output) as create,
            ):
                result = package.main(
                    [
                        "--prefix",
                        str(prefix),
                        "--no-register",
                        "--dmg-output",
                        str(output),
                    ]
                )

            self.assertEqual(result, 0)
            create.assert_called_once_with(app, output)


if __name__ == "__main__":
    unittest.main()
