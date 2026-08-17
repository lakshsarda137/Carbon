"""Best-effort adapter from a completed capture to the native UI contract."""

from __future__ import annotations

from typing import TextIO

from .ui_events import CaptureEvent, emit_event


def observe_capture(result, capture, profile: str, stream: TextIO | None) -> bool:
    """Emit a non-empty capture summary without participating in its success."""
    if stream is None:
        return False
    try:
        rendered = result.rendered
        if not rendered.text.strip():
            return False
        document = getattr(capture, "document", None) if capture is not None else None
        source = (
            getattr(document, "name", "")
            if document is not None
            else (getattr(capture, "app_name", "") if capture is not None else "")
        )
        event = CaptureEvent.create(
            text=rendered.text,
            source=source,
            profile=profile,
            tables=result.tables,
            rich=bool(rendered.html),
            warnings=len(result.warnings),
        )
        return emit_event(event, stream)
    except Exception:
        return False
