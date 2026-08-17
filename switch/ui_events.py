"""Small, private capture summaries for the native session-history UI.

This module deliberately knows nothing about clipboard representations.  It
serializes only the bounded metadata the Swift parent needs and treats the pipe
as an optional observer: losing the UI reader must never affect a capture.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from uuid import uuid4


EVENT_VERSION = 1
MAX_EXCERPT_CHARS = 180


@dataclass(frozen=True, slots=True)
class CaptureEvent:
    version: int
    id: str
    captured_at: str
    source: str
    profile: str
    excerpt: str
    chars: int
    tables: int
    rich: bool
    warnings: int

    @classmethod
    def create(
        cls,
        *,
        text: str,
        source: str,
        profile: str,
        tables: int,
        rich: bool,
        warnings: int,
        event_id: str | None = None,
        captured_at: datetime | None = None,
    ) -> CaptureEvent:
        instant = captured_at or datetime.now(UTC)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        return cls(
            version=EVENT_VERSION,
            id=event_id or str(uuid4()),
            captured_at=instant.isoformat(),
            source=Path(source).name if source else "Unknown source",
            profile=profile,
            excerpt=" ".join(text.split())[:MAX_EXCERPT_CHARS],
            chars=len(text),
            tables=max(0, int(tables)),
            rich=bool(rich),
            warnings=max(0, int(warnings)),
        )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def to_json_line(self) -> str:
        return json.dumps(
            self.to_dict(), ensure_ascii=False, separators=(",", ":")
        ) + "\n"


def emit_event(event: CaptureEvent, stream: TextIO) -> bool:
    """Write one event without allowing an optional UI pipe to break copying."""
    try:
        stream.write(event.to_json_line())
        stream.flush()
    except (BrokenPipeError, OSError, TypeError, ValueError):
        return False
    return True
