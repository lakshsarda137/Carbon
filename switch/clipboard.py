"""Pasteboard access: reading a selection out, and writing the result back.

The pasteboard is a negotiation rather than a document model (C3). Writing a
single representation would force every destination to accept that one; writing
several lets each take what it understands best.
"""

from __future__ import annotations

import time

from AppKit import (
    NSAttributedString,
    NSPasteboard,
    NSPasteboardTypeHTML,
    NSPasteboardTypeRTF,
    NSPasteboardTypeString,
)
from Foundation import NSData, NSMakeRange

# Chrome's carrier for web custom clipboard formats; Google Docs' own copy
# form travels inside it (`gdocs.py`).
DOCS_TYPE = "org.chromium.web-custom-data"

# Types worth preserving when we temporarily borrow the user's pasteboard.
_RESTORE_TYPES = (
    NSPasteboardTypeString,
    NSPasteboardTypeHTML,
    NSPasteboardTypeRTF,
    "public.utf16-external-plain-text",
    "com.apple.flat-rtfd",
    "public.png",
    "public.tiff",
    "public.file-url",
    DOCS_TYPE,
)


def _pb() -> NSPasteboard:
    return NSPasteboard.generalPasteboard()


# ---------------------------------------------------------------------------
# Borrow and return
# ---------------------------------------------------------------------------


def snapshot() -> list[tuple[str, bytes]]:
    """Copy the pasteboard's current contents so they can be put back (FR-8)."""
    pb = _pb()
    saved: list[tuple[str, bytes]] = []
    available = set(pb.types() or [])
    for t in _RESTORE_TYPES:
        if t not in available:
            continue
        data = pb.dataForType_(t)
        if data is not None:
            saved.append((t, bytes(data)))
    return saved


def restore(saved: list[tuple[str, bytes]]) -> None:
    pb = _pb()
    pb.clearContents()
    if not saved:
        return
    pb.declareTypes_owner_([t for t, _ in saved], None)
    for t, blob in saved:
        pb.setData_forType_(NSData.dataWithBytes_length_(blob, len(blob)), t)


def read_text() -> str:
    return _pb().stringForType_(NSPasteboardTypeString) or ""


def change_count() -> int:
    return _pb().changeCount()


def wait_for_change(previous: int, timeout: float = 1.5) -> bool:
    """Block briefly until the pasteboard is replaced, or give up.

    A synthetic copy is asynchronous: the keystroke returns immediately and the
    source application fills the pasteboard whenever it gets round to it.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _pb().changeCount() != previous:
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def rtf_from_html(html: str) -> bytes | None:
    """Convert our HTML to RTF via the system's own importer.

    Word prefers RTF, and letting AppKit do the conversion means tables arrive as
    real Word tables rather than as text that looks like one. Must be called on
    the main thread: the importer is WebKit-backed.
    """
    try:
        raw = html.encode("utf-8")
        data = NSData.dataWithBytes_length_(raw, len(raw))
        attributed, _ = NSAttributedString.alloc().initWithHTML_documentAttributes_(
            data, None
        )
        if attributed is None:
            return None
        rtf = attributed.RTFFromRange_documentAttributes_(
            NSMakeRange(0, attributed.length()), {}
        )
        return bytes(rtf) if rtf is not None else None
    except Exception:
        return None


def write(
    html: str, text: str, rtf: bytes | None = None, docs: bytes | None = None
) -> None:
    """Publish every representation we have, richest first.

    `docs` is Google Docs' own form under Chrome's custom-data type
    (`gdocs.py`); Docs reads it ahead of the HTML, nothing else reads it at all.
    """
    pb = _pb()
    pb.clearContents()

    types = []
    if html:
        types.append(NSPasteboardTypeHTML)
    if rtf:
        types.append(NSPasteboardTypeRTF)
    if docs:
        types.append(DOCS_TYPE)
    types.append(NSPasteboardTypeString)
    pb.declareTypes_owner_(types, None)

    if docs:
        pb.setData_forType_(NSData.dataWithBytes_length_(docs, len(docs)), DOCS_TYPE)
    if html:
        blob = html.encode("utf-8")
        pb.setData_forType_(
            NSData.dataWithBytes_length_(blob, len(blob)), NSPasteboardTypeHTML
        )
    if rtf:
        pb.setData_forType_(
            NSData.dataWithBytes_length_(rtf, len(rtf)), NSPasteboardTypeRTF
        )
    pb.setString_forType_(text, NSPasteboardTypeString)
