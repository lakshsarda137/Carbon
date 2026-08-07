#!/usr/bin/env python3
"""Put the source page and the pasted reconstruction side by side, in a browser.

`regression.py` says whether a rule held. This says what the paste *looks like*,
which is the only thing the user is actually judging, and it is how every
reported failure has been diagnosed: the rendered source on the left, the exact
HTML the clipboard receives on the right.

    python3 tests/preview.py                # the standard documents
    python3 tests/preview.py file.pdf 2     # one page of one file

Prints the path it wrote. Chrome will not let an automation tool open a file://
URL, so serve the directory when driving a browser:

    open "$(python3 tests/preview.py)"
    python3 -m http.server 8777 -d "$(dirname "$(python3 tests/preview.py)")"
"""
from __future__ import annotations

import base64
import html as html_mod
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fitz

from regression import (
    BANK,
    CIRCULAR,
    COVER,
    capture_between,
    capture_page,
    newest_resume,
)
from switch.pipeline import process

STYLE = """<!doctype html><meta charset=utf-8><title>switch: source vs paste</title>
<style>
body{font:13px -apple-system,sans-serif;margin:0;padding:16px;background:#f4f4f6}
section{background:#fff;border:1px solid #ddd;border-radius:6px;margin:0 0 24px;padding:12px}
h2{margin:0 0 2px;font-size:15px}
.meta{margin:0 0 10px;color:#666;font:11px ui-monospace,monospace}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:14px;align-items:start}
.col h3{margin:0 0 6px;font-size:11px;text-transform:uppercase;color:#888;letter-spacing:.06em}
img{width:100%;border:1px solid #ccc}
.paste{border:1px solid #ccc;min-height:120px;overflow-x:auto}
details{margin-top:8px;font:11px ui-monospace,monospace;color:#a00}
</style>
"""


def png(path: Path, pageno: int, zoom: float = 1.6) -> str:
    doc = fitz.open(str(path))
    pix = doc[pageno].get_pixmap(matrix=fitz.Matrix(zoom, zoom))
    return base64.b64encode(pix.tobytes("png")).decode()


def panel(title: str, path: Path, pageno: int, cap) -> str:
    if cap is None:
        return (
            f"<section><h2>{html_mod.escape(title)}</h2>"
            "<p>anchors not found in this file</p></section>"
        )
    r = process(cap)
    warn = "".join(f"<li>{html_mod.escape(w)}</li>" for w in r.warnings) or (
        "<li><em>none</em></li>"
    )
    meta = (
        f"tables={r.tables} integrity={r.integrity_ok} "
        f"elapsed={r.elapsed * 1000:.0f}ms chars={len(r.rendered.text)}"
    )
    return f"""
<section>
  <h2>{html_mod.escape(title)}</h2>
  <p class=meta>{html_mod.escape(meta)}</p>
  <div class=cols>
    <div class=col><h3>source (ground truth)</h3>
      <img src="data:image/png;base64,{png(path, pageno)}"></div>
    <div class=col><h3>pasted result</h3>
      <div class=paste>{r.rendered.html}</div></div>
  </div>
  <details><summary>warnings</summary><ul>{warn}</ul></details>
</section>"""


def standard() -> list[str]:
    resume = newest_resume()
    out: list[str] = []
    for path, pages in ((COVER, range(4)), (resume, [0]), (BANK, [0]), (CIRCULAR, [0])):
        if path is None or not path.exists():
            continue
        for pageno in pages:
            out.append(
                panel(f"{path.name} — page {pageno + 1}", path, pageno,
                      capture_page(path, pageno))
            )
    # A whole page contains everything by definition and cannot fail at a
    # boundary. These stop part-way through each structure.
    for label, path, pageno, first, last in (
        ("partial: into a banded table", COVER, 1,
         "How does your experience", "Free of spelling and grammar errors?"),
        ("partial: into a list inside a cell", CIRCULAR, 0,
         "Dress Rehearsal", "Food will be provided in school."),
        ("partial: inside a rotated grid", BANK, 0, "03 Dec 2024", "MONEY TRANSFER"),
        ("partial: mid-resume", resume, 0,
         "EDUCATION", "Trustee Distinguished Merit Scholarship"),
    ):
        if path is None or not path.exists():
            continue
        out.append(
            panel(f"{path.name} — {label}", path, pageno,
                  capture_between(path, pageno, first, last))
        )
    return out


def main() -> int:
    if len(sys.argv) > 1:
        path = Path(sys.argv[1]).expanduser()
        pageno = int(sys.argv[2]) - 1 if len(sys.argv) > 2 else 0
        parts = [
            panel(f"{path.name} — page {pageno + 1}", path, pageno,
                  capture_page(path, pageno))
        ]
    else:
        parts = standard()

    out = Path(tempfile.mkdtemp(prefix="switch-preview-")) / "compare.html"
    out.write_text(STYLE + "".join(parts), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
