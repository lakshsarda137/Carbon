from __future__ import annotations

import io
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path

from switch.ui_events import CaptureEvent, emit_event


class CaptureEventTests(unittest.TestCase):
    def event(self, text: str = "  First\n\tsecond   third  ") -> CaptureEvent:
        return CaptureEvent.create(
            text=text,
            source="Résumé.pdf",
            profile="document",
            tables=2,
            rich=True,
            warnings=1,
            event_id="4db216aa-e7f7-46b5-9f4f-c5a67f807792",
            captured_at=datetime(2026, 8, 17, 12, 30, tzinfo=UTC),
        )

    def test_serialized_shape_is_versioned_and_bounded(self) -> None:
        payload = self.event(" word\n" * 100).to_dict()

        self.assertEqual(
            set(payload),
            {
                "version", "id", "captured_at", "source", "profile",
                "excerpt", "chars", "tables", "rich", "warnings",
            },
        )
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["chars"], 600)
        self.assertLessEqual(len(payload["excerpt"]), 180)
        self.assertNotIn("\n", payload["excerpt"])

    def test_normalizes_whitespace_and_preserves_unicode(self) -> None:
        payload = self.event().to_dict()

        self.assertEqual(payload["excerpt"], "First second third")
        self.assertEqual(payload["source"], "Résumé.pdf")
        self.assertEqual(payload["captured_at"], "2026-08-17T12:30:00+00:00")

    def test_json_line_contains_no_clipboard_payload_or_path_fields(self) -> None:
        line = self.event("private text").to_json_line()

        self.assertTrue(line.endswith("\n"))
        self.assertNotIn("html", line.lower())
        self.assertNotIn("rtf", line.lower())
        self.assertNotIn("image", line.lower())
        self.assertNotIn("/Users/", line)

    def test_emitter_writes_one_json_line(self) -> None:
        stream = io.StringIO()

        self.assertTrue(emit_event(self.event(), stream))
        self.assertEqual(json.loads(stream.getvalue())["source"], "Résumé.pdf")

    def test_emitter_ignores_a_broken_pipe(self) -> None:
        class BrokenStream:
            def write(self, value: str) -> None:
                raise BrokenPipeError

            def flush(self) -> None:
                raise AssertionError("flush must not follow a failed write")

        self.assertFalse(emit_event(self.event(), BrokenStream()))

    def test_fixture_matches_the_serializer_contract(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "ui_capture_event.jsonl"
        self.assertEqual(fixture.read_text(encoding="utf-8"), self.event().to_json_line())


if __name__ == "__main__":
    unittest.main()
