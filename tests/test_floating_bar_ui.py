from __future__ import annotations

import unittest
from pathlib import Path


class FloatingBarUITests(unittest.TestCase):
    def test_uses_copy_to_clipboard_cue_not_audio_waveform(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "app" / "SwitchApp.swift"
        ).read_text(encoding="utf-8")
        floating_bar = source[source.index("private struct FloatingReadyBar") :]

        self.assertIn("CopyPasteCue", floating_bar)
        self.assertIn('"doc.on.doc"', floating_bar)
        self.assertIn('"clipboard"', floating_bar)
        self.assertNotIn("breathing", floating_bar)
        self.assertNotIn("ForEach(0..<4", floating_bar)


if __name__ == "__main__":
    unittest.main()
