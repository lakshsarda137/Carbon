from __future__ import annotations

import os
import plistlib
import tempfile
import unittest
from pathlib import Path

import package


class FrontendPackageTests(unittest.TestCase):
    def test_bundle_info_opens_as_a_regular_mac_app(self) -> None:
        info = package.bundle_info()

        self.assertEqual(info["CFBundleExecutable"], "Switch")
        self.assertFalse(info["LSUIElement"])
        self.assertIn("Accessibility", info["NSAccessibilityUsageDescription"])
        self.assertEqual(info["LSMinimumSystemVersion"], package.MIN_MACOS)

    def test_native_shell_keeps_the_python_backend_separate(self) -> None:
        self.assertEqual(package.FRONTEND_EXECUTABLE, "Switch")
        self.assertEqual(package.BACKEND_EXECUTABLE, "SwitchBackend")
        self.assertEqual(
            {path.name for path in package.FRONTEND_SOURCES},
            {"SwitchApp.swift", "HistoryBridge.swift"},
        )
        self.assertTrue(all(path.is_file() for path in package.FRONTEND_SOURCES))

    def test_native_shell_contains_the_promised_user_surfaces(self) -> None:
        source = package.FRONTEND_SOURCE.read_text(encoding="utf-8")

        for user_surface in (
            '"Home"',
            '"Copies"',
            '"Formats"',
            '"Settings"',
            '"Copy anything. Paste it beautifully."',
            '"Option + Shift + C"',
            '"SwitchBackend"',
            '"Needs Accessibility"',
            "BackendStatus",
            "FloatingBarController",
        ):
            with self.subTest(user_surface=user_surface):
                self.assertIn(user_surface, source)

    def test_native_shell_drains_private_backend_history_events(self) -> None:
        source = package.FRONTEND_SOURCE.read_text(encoding="utf-8")

        self.assertIn('"--ui-events-jsonl"', source)
        self.assertIn("Pipe()", source)
        self.assertIn("readabilityHandler", source)
        self.assertIn("JSONLineDecoder", source)
        self.assertIn("HistoryStore.shared", source)

    def test_dmg_stage_contains_the_complete_app_and_applications_link(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / "Switch.app"
            contents = app / "Contents"
            contents.mkdir(parents=True)
            with (contents / "Info.plist").open("wb") as handle:
                plistlib.dump({"CFBundleName": "Switch"}, handle)

            stage = root / "stage"
            package.stage_dmg(app, stage)

            self.assertTrue((stage / "Switch.app/Contents/Info.plist").is_file())
            applications = stage / "Applications"
            self.assertTrue(applications.is_symlink())
            self.assertEqual(os.readlink(applications), "/Applications")


if __name__ == "__main__":
    unittest.main()
