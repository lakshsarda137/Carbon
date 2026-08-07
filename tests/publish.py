#!/usr/bin/env python3
"""Exercise what the daemon does after `process()` returns.

`process()` is only half the hotkey. The other half is `publish()`: AppKit's
HTML-to-RTF importer, then three representations written to the real pasteboard.
Everything new in the output -- `<ol>`, `<u>`, a background on every cell, a
`<ul>` nested inside a `<td>` -- passes through that importer for the first
time, and a stage that has never been run is a stage that has never worked.

The user's own pasteboard is snapshotted and put back (FR-8).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from AppKit import (
    NSAttributedString,
    NSParagraphStyleAttributeName,
    NSPasteboard,
    NSPasteboardTypeHTML,
    NSPasteboardTypeRTF,
    NSPasteboardTypeString,
    NSTextAlignmentCenter,
)
from Foundation import NSData, NSMakeRange

from regression import (
    BANK,
    CIRCULAR,
    COVER,
    EQUATION,
    TRANSCRIPT,
    capture_page,
    newest_resume,
)
from switch import clipboard, daemon
from switch.model import fold
from switch.pipeline import process

DOCS = [
    ("cover letter p2 (banded tables)", COVER, 1),
    ("cover letter p4 (dark panel)", COVER, 3),
    ("circular (cells hold lists)", CIRCULAR, 0),
    ("bank statement (rotated grid)", BANK, 0),
    ("resume (tab stops)", newest_resume(), 0),
    ("formula sheet (subscripts)", EQUATION, 1),
    # A grid drawn under a wider rule -- the whole of it has to survive the
    # importer as cells, not as eleven paragraphs with a line between each.
    ("progress report (grid under a rule)", TRANSCRIPT, 0),
]


def _bag(text: str) -> dict:
    """Character multiset, the form every content check in this project uses."""
    out: dict = {}
    for c in text:
        out[c] = out.get(c, 0) + 1
    return out


def text_blocks(attributed) -> int:
    """How many table cells the importer built, across the whole document.

    AppKit represents a cell as an `NSTextTableBlock` on the paragraph style of
    the text inside it. Nothing about it appears in the string, so the string
    cannot answer whether a table survived the round trip.
    """
    total = index = 0
    while index < attributed.length():
        style, span = attributed.attribute_atIndex_effectiveRange_(
            NSParagraphStyleAttributeName, index, None
        )
        if style is not None and style.textBlocks():
            total += len(style.textBlocks())
        index = max(span.location + span.length, index + 1)
    return total


def rtf_string(blob: bytes):
    data = NSData.dataWithBytes_length_(blob, len(blob))
    attributed, _ = NSAttributedString.alloc().initWithRTF_documentAttributes_(
        data, None
    )
    return attributed


def rtf_text(blob: bytes) -> str:
    attributed = rtf_string(blob)
    return str(attributed.string()) if attributed is not None else ""


def centred_paragraphs(attributed) -> int:
    """How many paragraphs the importer came back with set to centre.

    `text-align` is a property the HTML states and the importer is free to
    ignore; RTF has its own alignment and nothing guarantees the two are wired
    together. Counted here rather than assumed, because a centring that survives
    to the pasteboard as HTML and is dropped on the way into RTF is a centring
    Word and TextEdit never see.
    """
    if attributed is None:
        return 0
    seen, index, length = 0, 0, attributed.length()
    while index < length:
        style, rng = attributed.attribute_atIndex_effectiveRange_(
            NSParagraphStyleAttributeName, index, None
        )
        if style is not None and style.alignment() == NSTextAlignmentCenter:
            seen += 1
        index = max(index + 1, rng.location + rng.length)
    return seen


def main() -> int:
    log = daemon.Log(Path("/dev/null"), echo=False)
    mine = clipboard.snapshot()
    failures = 0
    try:
        for label, path, pageno in DOCS:
            if path is None or not path.exists():
                print(f"–  {label}: not present")
                continue
            result = process(capture_page(path, pageno))
            daemon.publish(result, [], log)

            pb = NSPasteboard.generalPasteboard()
            got_text = pb.stringForType_(NSPasteboardTypeString) or ""
            html_data = pb.dataForType_(NSPasteboardTypeHTML)
            rtf_data = pb.dataForType_(NSPasteboardTypeRTF)
            got_html = bytes(html_data).decode("utf-8") if html_data else ""
            rtf = bytes(rtf_data) if rtf_data else b""

            checks = [
                ("html reaches the pasteboard", got_html == result.rendered.html),
                ("plain text reaches the pasteboard", got_text == result.rendered.text),
                ("rtf is produced", len(rtf) > 200),
            ]
            if rtf:
                attributed = rtf_string(rtf)
                flat = str(attributed.string()) if attributed is not None else ""
                wants_centre = "text-align:center" in result.rendered.html
                checks.append((
                    "rtf keeps centred lines centred",
                    (centred_paragraphs(attributed) > 0) == wants_centre,
                ))
                # AppKit's importer draws list markers itself, so the round trip
                # is compared the way the content check compares everything else.
                #
                # A drawn marker is not in `attributed.string()` at all -- the
                # list draws it, nothing stores it -- while the plain form has
                # to spell it out, and `added_markers` is the enumeration of
                # exactly which characters those are. On a page of numbered
                # lists that is a dozen "1." and "(a)", so comparing against the
                # plain text unadjusted reports a loss the importer did not
                # cause. Subtracting the enumerated markers is the same
                # discipline `dropped_markers` applies from the other side; it
                # is not a relaxation, because anything absent that is *not* one
                # of them still fails.
                want = _bag(fold(result.rendered.text))
                for c, n in _bag(fold(result.rendered.added_markers)).items():
                    want[c] = want.get(c, 0) - n
                have = _bag(fold(flat))
                missing = sum(
                    1 for c, n in want.items() if n > have.get(c, 0)
                )
                checks.append(("rtf carries the content", missing == 0))
                # A cell is an NSTextTableBlock in the paragraph style, not a
                # tab in the string. The old check looked for a tab anywhere in
                # the flat text, which every one of these pages has for other
                # reasons -- it passed on a page whose table the importer had
                # dropped entirely, and it would have passed with tables
                # switched off. The count trails the name so a page with no
                # cells says so rather than passing quietly.
                cells = got_html.count("<td")
                checks.append((
                    f"rtf keeps every cell as a cell ({cells} in the html)",
                    text_blocks(attributed) >= cells,
                ))
            bad = [d for d, ok in checks if not ok]
            failures += len(bad)
            mark = "✓" if not bad else "✗"
            print(f"{mark}  {label}: {len(checks) - len(bad)}/{len(checks)} "
                  f"(html {len(got_html)}B, rtf {len(rtf)}B)")
            for d in bad:
                print(f"      FAILED: {d}")
    finally:
        clipboard.restore(mine)
        restored = clipboard.read_text()
        print()
        print(f"clipboard restored: {len(restored)} chars back")
    print("daemon publish path is sound" if not failures
          else f"{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
