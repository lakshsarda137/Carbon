from __future__ import annotations

import unittest
from pathlib import Path


class DynamicHistoryUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = (
            Path(__file__).resolve().parents[1] / "app" / "SwitchApp.swift"
        ).read_text(encoding="utf-8")

    def test_home_and_copies_use_the_shared_history_store(self) -> None:
        self.assertGreaterEqual(self.source.count("HistoryStore.shared"), 3)
        self.assertNotIn("CopyRecord.samples", self.source)
        self.assertNotIn("static let samples", self.source)

    def test_history_has_real_empty_clear_and_filter_controls(self) -> None:
        self.assertIn('"No copies yet"', self.source)
        self.assertIn('Button("Clear history")', self.source)
        self.assertIn("history.clear()", self.source)
        self.assertIn("history.filtered(query: query, profile: selectedFilter)", self.source)

    def test_plain_text_capture_is_labeled(self) -> None:
        self.assertIn('record.rich ? "Rich" : "Plain text"', self.source)


if __name__ == "__main__":
    unittest.main()
