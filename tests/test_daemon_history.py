from __future__ import annotations

import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from switch.history_observer import observe_capture


class DaemonHistoryTests(unittest.TestCase):
    def result(self, text: str = "Copied words", html: str = "<p>Copied words</p>"):
        return SimpleNamespace(
            rendered=SimpleNamespace(text=text, html=html),
            warnings=["fallback used"],
            tables=1,
        )

    def capture(self):
        return SimpleNamespace(
            document=Path("/Users/example/Documents/Actual brief.pdf"),
            app_name="Preview",
        )

    def test_nonempty_capture_emits_bounded_metadata(self) -> None:
        stream = io.StringIO()

        self.assertTrue(observe_capture(self.result(), self.capture(), "document", stream))

        payload = json.loads(stream.getvalue())
        self.assertEqual(payload["source"], "Actual brief.pdf")
        self.assertEqual(payload["profile"], "document")
        self.assertEqual(payload["excerpt"], "Copied words")

    def test_empty_capture_or_missing_stream_does_not_emit(self) -> None:
        stream = io.StringIO()

        self.assertFalse(observe_capture(self.result(text="", html=""), self.capture(), "document", stream))
        self.assertFalse(observe_capture(self.result(), self.capture(), "document", None))
        self.assertEqual(stream.getvalue(), "")

    def test_closed_ui_pipe_is_nonfatal(self) -> None:
        class BrokenStream:
            def write(self, value: str) -> None:
                raise BrokenPipeError

            def flush(self) -> None:
                pass

        self.assertFalse(
            observe_capture(self.result(), self.capture(), "document", BrokenStream())
        )

    def test_daemon_observes_only_after_publish_and_carries_profile(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "switch" / "daemon.py"
        ).read_text(encoding="utf-8")
        drain = source[source.index("    def drain(") : source.index("    def note(")]

        self.assertLess(drain.index("publish(result"), drain.index("observe_capture("))
        self.assertIn("result, saved, cap, profile", drain)

    def test_once_mode_keeps_the_capture_source_for_its_event(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "switch" / "daemon.py"
        ).read_text(encoding="utf-8")
        start = source.rindex("    if args.once:")
        once = source[start : source.index("    return Daemon(", start)]

        self.assertIn("result, saved, cap = run_capture", once)
        self.assertIn("observe_capture(result, cap, args.profile, event_stream)", once)


if __name__ == "__main__":
    unittest.main()
