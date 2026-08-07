"""Reading the live selection out of whichever application is frontmost.

There is no OS-level record of a selection (C1). Accessibility is a protocol the
application chooses to answer (C2), so this asks in the order that loses least:
the application's own description first, and a synthetic copy only if that fails.

Preview answers well. Its window exposes the source file, which is what makes
recovering real typography possible at all, and each page element reports its own
share of the selection, which gives page attribution for free.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

import Quartz
from AppKit import NSWorkspace
from ApplicationServices import (
    AXUIElementCopyAttributeNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    AXValueGetValue,
    kAXTrustedCheckOptionPrompt,
    kAXValueCGRectType,
)

from . import clipboard
from .geometry import Drag

KEY_C = 8


@dataclass
class Capture:
    """Everything gathered at the instant the user asked (FR-2)."""

    text: str = ""
    document: Path | None = None
    page_texts: dict[int, str] = field(default_factory=dict)
    app_name: str = ""
    layers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Where the selection was made, when it was made with the mouse. The
    # strongest evidence there is: it says which part of the document was
    # pointed at without anyone having to agree about text.
    drag: Drag | None = None

    def __bool__(self) -> bool:
        return bool(self.text.strip())


# ---------------------------------------------------------------------------
# The drag
#
# The event tap sees every mouse-down and mouse-up already. Recording the pair
# costs two tuples and no work at all inside the callback, which must never
# block: the system switches off a tap that stalls.
# ---------------------------------------------------------------------------

_PENDING: dict = {"start": None, "at": 0.0}
_LAST: Drag | None = None


def note_mouse(down: bool, point: tuple[float, float]) -> None:
    """Record one end of a drag, from the tap callback."""
    global _LAST
    if down:
        _PENDING["start"] = point
        _PENDING["at"] = time.monotonic()
        return
    if _PENDING["start"] is None:
        return
    _LAST = Drag(start=_PENDING["start"], end=point, at=time.monotonic())
    _PENDING["start"] = None


def last_drag() -> Drag | None:
    return _LAST


# ---------------------------------------------------------------------------
# Accessibility helpers
# ---------------------------------------------------------------------------


def trusted(prompt: bool = False) -> bool:
    """Whether this process may read another application's selection.

    The grant is per bundle identity, not per user. A daemon started as a child
    of a terminal inherits the terminal's grant and looks fine; the same code
    launched by Launch Services -- which is how a Services menu item starts it --
    is a different identity with no grant at all, and exits before it can
    register anything.

    `prompt` asks the system to show its own dialog, which is the only way the
    bundle appears in the Accessibility list before it has ever been granted.
    """
    if not prompt:
        return bool(AXIsProcessTrusted())
    return bool(
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    )


def _attr(element, name):
    if element is None:
        return None
    try:
        err, value = AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None
    except Exception:
        return None


def _rect(value) -> tuple[float, float, float, float] | None:
    """Unwrap an `AXValue` holding a CGRect into plain numbers."""
    if value is None:
        return None
    try:
        ok, rect = AXValueGetValue(value, kAXValueCGRectType, None)
        if not ok:
            return None
        return (
            float(rect.origin.x), float(rect.origin.y),
            float(rect.size.width), float(rect.size.height),
        )
    except Exception:
        return None


def _names(element) -> list[str]:
    if element is None:
        return []
    try:
        err, value = AXUIElementCopyAttributeNames(element, None)
        return list(value) if err == 0 else []
    except Exception:
        return []


def frontmost():
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None, ""
    return AXUIElementCreateApplication(app.processIdentifier()), (
        app.localizedName() or ""
    )


def document_path(window) -> Path | None:
    """The file behind the frontmost window, if the application exposes one."""
    url = _attr(window, "AXDocument")
    if not url:
        return None
    parsed = urlparse(str(url))
    if parsed.scheme and parsed.scheme != "file":
        return None
    path = Path(unquote(parsed.path or str(url)))
    return path if path.exists() else None


def _collect_selection(element, depth: int = 0, out: dict | None = None) -> dict:
    """Walk the window for selected text, recording per-page contributions.

    Returns {"whole": str, "pages": {index: str}}. The topmost element reporting
    a selection covers all of it; AXPage children partition it by page.
    """
    if out is None:
        out = {"whole": "", "pages": {}, "frames": {}, "page_seq": 0}
    if depth > 6 or element is None:
        return out

    names = _names(element)
    role = _attr(element, "AXRole")

    if role == "AXPage":
        index = out["page_seq"]
        out["page_seq"] += 1
        if "AXSelectedText" in names:
            text = _attr(element, "AXSelectedText")
            if text:
                out["pages"][index] = str(text)
        # The page's rectangle on screen. This is the whole of the mapping
        # between where the user pointed and where that is in the file, and it
        # costs one attribute read. `AXBoundsForRange` and
        # `AXSelectedTextRange` are *not* exposed by Preview's pages, so the
        # selection's own geometry cannot be asked for directly -- but it does
        # not need to be, because the drag that made it is ours already.
        frame = _rect(_attr(element, "AXFrame"))
        if frame is not None:
            out["frames"][index] = frame
        return out  # do not descend; the page's own value is authoritative

    if "AXSelectedText" in names and not out["whole"]:
        text = _attr(element, "AXSelectedText")
        if text:
            out["whole"] = str(text)

    for child in _attr(element, "AXChildren") or []:
        _collect_selection(child, depth + 1, out)
    return out


def _candidate_windows(app) -> list:
    """The app's windows, most likely to hold the selection first."""
    ordered = []
    for element in (_attr(app, "AXFocusedWindow"), _attr(app, "AXMainWindow")):
        if element is not None and not any(element == w for w in ordered):
            ordered.append(element)
    for element in _attr(app, "AXWindows") or []:
        if element is not None and not any(element == w for w in ordered):
            ordered.append(element)
    return ordered


def _window_with_selection(app):
    """Pick the window that actually has a selection, and return what it says."""
    windows = _candidate_windows(app)
    for element in windows:
        found = _collect_selection(element)
        if found["whole"].strip() or any(v.strip() for v in found["pages"].values()):
            return element, found
    first = windows[0] if windows else None
    return first, _collect_selection(first)


# ---------------------------------------------------------------------------
# Synthetic copy
# ---------------------------------------------------------------------------


def _key(code: int, flags) -> None:
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.012)


def synthetic_copy(timeout: float = 1.5) -> str:
    """Press Cmd+C on the user's behalf and read what arrives.

    The universal fallback: an application that will not describe its selection
    will still serialise it when asked to copy. The pasteboard is borrowed and
    returned by the caller (FR-8).
    """
    before = clipboard.change_count()
    _key(KEY_C, Quartz.kCGEventFlagMaskCommand)
    if not clipboard.wait_for_change(before, timeout):
        return ""
    return clipboard.read_text()


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def capture(allow_synthetic: bool = True) -> Capture:
    """Gather the selection and everything known about where it came from."""
    result = Capture()
    if not trusted():
        result.warnings.append(
            "Accessibility permission not granted; no layer can be read. "
            "Grant it in System Settings > Privacy & Security > Accessibility."
        )
        return result

    app, name = frontmost()
    result.app_name = name
    if app is None:
        result.warnings.append("no frontmost application")
        return result

    # An application may have many windows open, and the one it calls focused is
    # not reliably the one holding the selection -- Preview with several
    # documents open will hand back a different file entirely. The window that
    # actually reports selected text is the authoritative one, because reading
    # the wrong window means reading the wrong document.
    window, found = _window_with_selection(app)

    # A window that reports no attributes at all is not a window without a
    # document; it is a window this process is not allowed to read. The two
    # produce the same empty result and mean opposite things, and saying "the
    # application does not expose a source file" of Preview -- which always does
    # -- sent a real diagnosis off after the wrong half of the system.
    #
    # `AXIsProcessTrusted()` does not settle it. The grant is read when the
    # connection to the accessibility server is made, so a process that was
    # running when the grant was given reports itself trusted and is still
    # refused. Only restarting it picks the grant up.
    if window is not None and not _names(window):
        result.warnings.append(
            f"{name or 'the application'} will not describe its windows to this "
            "process. Accessibility is granted to a process when it starts, so "
            "if the grant was added while this was already running, quit it and "
            "start it again."
        )

    result.document = document_path(window)
    if result.document:
        result.layers.append("document")
    else:
        result.warnings.append(
            f"{name or 'the application'} does not expose a source file; "
            "typography cannot be recovered from the original"
        )

    # The drag, married to the page rectangles the same window just reported.
    # Kept whether or not it turns out to be usable: `process` decides that, and
    # a keyboard selection legitimately has none.
    drag = last_drag()
    if drag is not None and found["frames"]:
        result.drag = Drag(
            start=drag.start, end=drag.end, at=drag.at, frames=found["frames"]
        )
        if result.drag.usable():
            result.layers.append("drag-geometry")

    if found["whole"]:
        result.text = found["whole"]
        result.layers.append("accessibility")
    if found["pages"]:
        result.page_texts = found["pages"]
        result.layers.append("page-attribution")
        if not result.text:
            result.text = "".join(
                found["pages"][k] for k in sorted(found["pages"])
            )

    if not result.text and allow_synthetic:
        saved = clipboard.snapshot()
        try:
            text = synthetic_copy()
        finally:
            clipboard.restore(saved)
        if text:
            result.text = text
            result.layers.append("clipboard")

    if not result.text:
        result.warnings.append(
            "nothing selected, or the application reports no selection"
        )
    return result
