#!/usr/bin/env python3
"""What a destination actually draws, measured — not what the markup says.

Every failure the user has found and the suite has not was invisible to an
assertion over the HTML string and obvious in one look at a rendering. Dates
broken over two lines on every entry of a résumé. A rule that no longer fitted
its column. A table's own margin pushed down into every one of its cells. The
suite read attributes and passed; the user rendered it and did not.

`preview.py` puts a rendering in front of a human. This puts one in front of the
suite: Chrome lays the page out and hands the geometry back, and the claims made
about it are the ones a reader would make.

Two things make it worth having rather than one more assertion:

* **The claims never name the mechanism that satisfies them.** "At most one
  piece of a line may wrap" is true of the document and stays true whatever
  `_aligned_rows_html` emits, so an emitter that goes back to a fixed layout
  fails it. Checking for `white-space:nowrap` in the string would have been
  vacuous — it can only ever confirm that the code does what the code does.

* **It runs at several widths.** The destination is narrower than the page the
  document was set on, and the type does not shrink with it. That single fact is
  what broke every date on the résumé, and it is invisible at exactly one width.

    python3 tests/render.py            # the standard documents
    python3 tests/render.py --corpus 25
    python3 tests/render.py file.pdf 0
"""
from __future__ import annotations

import base64
import glob
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fitz  # noqa: E402

from switch.capture import Capture  # noqa: E402
from switch.evidence import PageIndex, order_variants  # noqa: E402
import switch.emit as _emit  # noqa: E402
from switch.pipeline import process  # noqa: E402

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

# A Google Docs body is about 468pt of a 612pt page, which is 624 CSS pixels.
# The others bracket it: a narrow column and a wide one. A layout that only
# works at one width is the bug, so one width cannot be the test.
WIDTHS = (624, 460, 900)

# The measuring script. Reports, for every table cell, its text, its box and how
# many line boxes it actually drew — the last from a Range over its contents,
# which gives one client rect per line, rather than from a height divided by a
# line-height that may be reported as "normal".
PROBE = """
(function () {
  function lines(el) {
    var r = document.createRange();
    r.selectNodeContents(el);
    var tops = {}, n = 0;
    var rects = r.getClientRects();
    for (var i = 0; i < rects.length; i++) {
      var t = Math.round(rects[i].top);
      if (rects[i].width <= 0 && rects[i].height <= 0) continue;
      if (!(t in tops)) { tops[t] = 1; n++; }
    }
    return n || 1;
  }
  var body = document.getElementById('paste');
  var out = {width: body.clientWidth, cells: [], overflow: []};
  var all = document.querySelectorAll('#paste *');
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    if (el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0) {
      out.overflow.push({tag: el.tagName,
                         need: el.scrollWidth, have: el.clientWidth,
                         text: (el.textContent || '').slice(0, 60)});
    }
  }
  // Every table gets an identity of its own: `rowIndex` restarts at 0 in each
  // one, so without this two tables' first rows are indistinguishable and two
  // dates from different employers read as one row breaking twice.
  var tables = document.querySelectorAll('#paste table');
  for (var t = 0; t < tables.length; t++) tables[t].dataset.t = String(t);
  var tds = document.querySelectorAll('#paste td');
  for (var j = 0; j < tds.length; j++) {
    var td = tds[j], box = td.getBoundingClientRect();
    var owner = td.closest('table');
    out.cells.push({
      text: (td.textContent || '').replace(/\\s+/g, ' ').trim(),
      lines: lines(td),
      row: td.parentNode.rowIndex,
      table: owner ? owner.dataset.t : '?',
      left: Math.round(box.left), right: Math.round(box.right)
    });
  }
  out.pageOverflow = body.scrollWidth > body.clientWidth + 1
    ? {tag: 'the paste itself', need: body.scrollWidth, have: body.clientWidth, text: ''}
    : null;
  document.title = btoa(unescape(encodeURIComponent(JSON.stringify(out))));
})();
"""


def render(html: str, width: int) -> dict:
    """Lay `html` out at `width` CSS pixels and report the geometry back."""
    page = (
        "<!doctype html><meta charset=utf-8>"
        "<body style='margin:0'>"
        f"<div id=paste style=\"width:{width}px;"
        "font-family:'Times New Roman',Times,serif\">" + html + "</div>"
        "<script>" + PROBE + "</script>"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
        fh.write(page)
        path = fh.name
    dom = subprocess.run(
        [str(CHROME), "--headless", "--disable-gpu", "--no-sandbox",
         "--virtual-time-budget=1500", "--dump-dom", f"file://{path}"],
        capture_output=True, text=True, timeout=60,
    ).stdout
    Path(path).unlink(missing_ok=True)
    match = re.search(r"<title>([A-Za-z0-9+/=]*)</title>", dom)
    if not match or not match.group(1):
        return {}
    return json.loads(base64.b64decode(match.group(1)).decode())


class StopPieces:
    """The pieces of every stop row, recorded as the emitter lays them out.

    The claim being checked is about the *document*: each of these was one
    visual line on the page, because `_stop_row` admits nothing else. Which of
    them the emitter then chose to protect is not part of the claim, so it is
    deliberately not recorded — reading that back would only confirm the code
    agrees with itself.
    """

    def __init__(self) -> None:
        self.texts: set[str] = set()
        self._original = _emit._aligned_rows_html

    def __enter__(self):
        def spy(paragraphs, *args, **kwargs):
            for paragraph in paragraphs:
                for line in paragraph.lines:
                    text = re.sub(
                        r"\s+", " ", "".join(r.text for r in line.runs)
                    ).strip()
                    if text:
                        self.texts.add(text)
            return self._original(paragraphs, *args, **kwargs)

        _emit._aligned_rows_html = spy
        return self

    def __exit__(self, *exc):
        _emit._aligned_rows_html = self._original


def audit(path: Path, pageno: int) -> list[tuple[str, bool, str]]:
    """Render one page's paste at every width and report what a reader would see."""
    doc = fitz.open(str(path))
    index = PageIndex(order_variants(doc, pageno)[0])
    if len(index.raw) < 120:
        return []
    with StopPieces() as pieces:
        result = process(Capture(
            text=index.raw, document=path, app_name="Preview",
            layers=["document", "accessibility"],
        ))
    html = result.rendered.html
    if not html:
        return []

    findings: list[tuple[str, bool, str]] = []
    for width in WIDTHS:
        seen = render(html, width)
        if not seen:
            findings.append(("rendered at all", False, f"{width}px: no geometry"))
            continue
        where = f"{path.name} p{pageno + 1} @{width}px"

        # 1. Nothing may be drawn outside the width the destination gave it.
        # A container that overflows is content the reader cannot see.
        culprits = seen["overflow"] + ([seen["pageOverflow"]]
                                       if seen.get("pageOverflow") else [])
        if culprits:
            worst = max(culprits, key=lambda c: c["need"] - c["have"])
            findings.append((
                "nothing overflows the destination's width", False,
                f"{where}: {worst.get('tag','page')} needs "
                f"{worst.get('need','?')} of {worst.get('have','?')}px "
                f"— {worst.get('text','')!r}"
            ))

        # 2. A piece that was one line on the page is one line in the paste.
        # The exception is the running text of its row, which is what should
        # absorb a destination narrower than the page: one per row, no more.
        broken: dict[tuple, list[str]] = {}
        for cell in seen["cells"]:
            if cell["lines"] > 1 and cell["text"] in pieces.texts:
                broken.setdefault((cell["table"], cell["row"]), []).append(
                    cell["text"]
                )
        bad = {k: v for k, v in broken.items() if len(v) > 1} if broken else {}
        # More than one broken piece in a row is unambiguous. Exactly one is the
        # row's running text and is allowed — unless the row has only entries in
        # it, which `audit` cannot tell apart and does not claim to.
        if bad:
            first = next(iter(bad.values()))
            findings.append((
                "at most one piece of a line wraps", False,
                f"{where}: {len(bad)} row(s) break more than one piece, "
                f"e.g. {first[:2]}"
            ))
    return findings


def main() -> int:
    if not CHROME.exists():
        print(f"no renderer at {CHROME}")
        return 1
    args = sys.argv[1:]
    targets: list[tuple[Path, int]] = []
    if args and args[0] == "--corpus":
        count = int(args[1]) if len(args) > 1 else 20
        random.seed(7)
        files = sorted(glob.glob(str(Path.home() / "Downloads" / "*.pdf")))
        random.shuffle(files)
        targets = [(Path(f), 0) for f in files[:count]]
    elif args:
        targets = [(Path(args[0]), int(args[1]) if len(args) > 1 else 0)]
    else:
        from regression import BANK, COVER, newest_resume
        for path in (newest_resume("Rice University"), COVER, BANK):
            if path and Path(path).exists():
                targets.append((Path(path), 0))

    failed = pages = 0
    for path, pageno in targets:
        try:
            findings = audit(path, pageno)
        except Exception as exc:
            print(f"✗ {path.name} p{pageno + 1}: raised {exc!r}")
            failed += 1
            continue
        pages += 1
        bad = [f for f in findings if not f[1]]
        if not bad:
            print(f"✓ {path.name} p{pageno + 1}")
            continue
        failed += len(bad)
        print(f"✗ {path.name} p{pageno + 1}")
        for claim, _, detail in bad:
            print(f"    {claim}: {detail}")
    print(f"\n{pages} page(s) rendered, {failed} finding(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
