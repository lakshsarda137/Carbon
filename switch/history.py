"""The last few copies, so one of them can be put back on the pasteboard.

macOS has no clipboard history: the copy before this one is gone. That costs
more here than it does in general, because a capture is not a keystroke -- it
locates the selection in the source file, recovers its structure and typography,
and can take the best part of a second. Losing one to a stray Cmd+C means paying
for it again, and the user has to go back to the document to do it.

An entry is *finished output*, never a document. By the time a result reaches
here it is the three representations the pasteboard receives and nothing else
(C3), so replaying an entry writes back exactly the bytes the first paste
received: nothing is re-derived, no structure gets a second chance to come out
differently, and the integrity check that passed once (SR-1) covers every replay
of it. That is the whole reason this is cheap -- a history of *captures* would
have to keep the documents.

Held in memory only, and only for captures the user asked for. Capture stays
explicit and user-initiated (NG3): nothing watches the pasteboard, so an
ordinary Cmd+C anywhere on the machine is not recorded here. And the documents
themselves are still never stored (NG1). A list that dies with the process keeps
both of those true without asking anyone to trust a file on disk.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# How many copies are kept. The useful range is a menu you can read at a glance;
# past that the list is a search problem and a menu is the wrong surface for it.
DEFAULT_LIMIT = 15
MAX_LIMIT = 50

# Menu items are one line and a menu is not a document viewer, so a label is a
# recognition aid, not a preview.
LABEL_CHARS = 46


@dataclass
class Entry:
    """One copy, in the exact forms the pasteboard was given."""

    html: str
    text: str
    rtf: bytes | None = None
    # Google Docs' own form, when the copy was made on the docs profile.
    docs: bytes | None = None
    # The document it came from, for telling two similar copies apart.
    source: str = ""
    at: float = field(default_factory=time.time)

    def same_as(self, other: "Entry") -> bool:
        return self.text == other.text and self.html == other.html

    @property
    def label(self) -> str:
        """The first line that has anything visible on it.

        Not simply `text[:n]`: a capture frequently opens with a heading, a
        blank line, or a table row whose first cell is empty, and a label made
        of the leading whitespace identifies nothing.
        """
        for raw in self.text.splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            if len(line) <= LABEL_CHARS:
                return line
            return line[: LABEL_CHARS - 1].rstrip() + "…"
        return "(no text)"

    @property
    def detail(self) -> str:
        """Where it came from and when -- what separates two similar labels."""
        when = time.strftime("%H:%M", time.localtime(self.at))
        parts = [p for p in (self.source, when) if p]
        parts.append(f"{len(self.text)} characters")
        if not self.html:
            # Worth saying: this one pastes without typography or structure, and
            # a user choosing between two copies of the same page should know.
            parts.append("plain text only")
        return "  ·  ".join(parts)


class History:
    """The N most recent copies, newest first."""

    def __init__(self, limit: int = DEFAULT_LIMIT):
        self.limit = max(0, min(int(limit), MAX_LIMIT))
        self.entries: list[Entry] = []

    def add(self, entry: Entry) -> None:
        if self.limit <= 0:
            return
        # The same copy made twice is one entry moved to the front, not two
        # identical rows. Re-capturing a selection because the first paste went
        # somewhere wrong is a normal thing to do.
        self.entries = [e for e in self.entries if not e.same_as(entry)]
        self.entries.insert(0, entry)
        del self.entries[self.limit :]

    def clear(self) -> None:
        self.entries.clear()

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __getitem__(self, index: int) -> Entry:
        return self.entries[index]
