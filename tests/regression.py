#!/usr/bin/env python3
"""Every failure found so far, checked through the real pipeline.

Each case here is a bug that shipped. They are run through `process()` -- the
same entry point the daemon uses -- rather than through the individual stage that
happens to be under suspicion, because every regression so far has come from
verifying a stage in isolation and assuming the whole path behaved the same way.

    python3 tests/regression.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import glob
import json
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fitz  # noqa: E402

from switch.capture import Capture  # noqa: E402
from switch.evidence import PageIndex, extract_runs, order_variants  # noqa: E402
from switch.model import (  # noqa: E402
    SYMBOL_PUA_BASE,
    SYMBOL_TO_UNICODE,
    is_symbol_font,
)
from switch.pipeline import process  # noqa: E402

DOWNLOADS = Path.home() / "Downloads"
# Documents whose file names carry personal details are named in a local file
# that is never committed; the defaults are what anyone else would call them.
_LOCAL = Path(__file__).with_name("local_documents.json")
LOCAL_NAMES = json.loads(_LOCAL.read_text()) if _LOCAL.exists() else {}
COVER = DOWNLOADS / "Cover Letter Guidelines.pdf"
BANK = DOWNLOADS / "AU Bank Statement Dec24.pdf"
CIRCULAR = DOWNLOADS / "ANNUAL FUNCTION CIRCULAR (6-12) 09.10.23 (1).pdf"
REMITTANCE = DOWNLOADS / "62339480208136532863.pdf"
EQUATION = Path.home() / "Desktop" / "IMPORTANT_FORMULAE_FOR_COMPETITIVE_EXAMS.pdf"


def capture_page(path: Path, pageno: int) -> Capture:
    """A capture of a whole page, as the application would report it."""
    doc = fitz.open(str(path))
    index = PageIndex(order_variants(doc, pageno)[0])
    return Capture(
        text=index.raw,
        document=path,
        app_name="Preview",
        layers=["document", "accessibility"],
    )


def capture_between(path: Path, pageno: int, first: str, last: str) -> Capture:
    """A partial selection, reported in the order the file stores it (C8).

    A whole page contains everything by definition and so cannot fail at a
    boundary. Every boundary bug found so far has needed a drag that starts and
    ends part-way through something.
    """
    doc = fitz.open(str(path))
    raw = "".join(r.text for r in extract_runs(doc, pageno))
    a, b = raw.find(first), raw.find(last)
    if a < 0 or b < 0 or b + len(last) <= a:
        return None
    return Capture(
        text=raw[a : b + len(last)],
        document=path,
        app_name="Preview",
        layers=["document", "accessibility"],
    )


def rows_of(html: str) -> list[list[str]]:
    """Every table row, as the list of its cells' style attributes."""
    return [
        re.findall(r"<td([^>]*)>", row)
        for row in re.findall(r"<tr>(.*?)</tr>", html, re.S)
    ]


def cell_holding(html: str, needle: str) -> str | None:
    """The style attribute of the cell a phrase is rendered in."""
    for match in re.finditer(r"<td([^>]*)>(.*?)</td>", html, re.S):
        if needle in re.sub(r"<[^>]+>", "", match.group(2)):
            return match.group(1)
    return None


def cell_body(html: str, needle: str) -> str:
    """The rendered contents of the cell a phrase appears in."""
    for match in re.finditer(r"<td[^>]*>((?:(?!</td>).)*)</td>", html, re.S):
        if needle in re.sub(r"<[^>]+>", "", match.group(1)):
            return match.group(1)
    return ""


def unrenderable(text: str) -> list[str]:
    """Characters no destination can draw: private-use codepoints.

    A Symbol-font bullet is U+F0B7, which means "bullet" only to the font that
    was left behind in the PDF. Anywhere else it is an empty box.
    """
    return [c for c in text if 0xE000 <= ord(c) <= 0xF8FF]


def bold_fraction(result) -> float:
    html = result.rendered.html
    inside = sum(len(part.split("</b>")[0]) for part in html.split("<b>")[1:])
    text = len(result.rendered.text) or 1
    return inside / text


# ---------------------------------------------------------------------------
# Cases. Each returns a list of (description, passed) checks.
# ---------------------------------------------------------------------------


def case_bulleted_page():
    """Bullets drawn as vector art, on a coloured panel."""
    r = process(capture_page(COVER, 1))
    html, text = r.rendered.html, r.rendered.text
    return [
        ("integrity holds", r.integrity_ok),
        ("recovers drawn bullets as a list", html.count("<li") >= 8),
        ("carries the page background", "background-color" in html),
        ("no bullet stranded on its own line", "\n•\n" not in text and not text.strip().startswith("•\n")),
        ("emphasis stays a minority", bold_fraction(r) < 0.4),
    ]


def case_dark_panel():
    """Pale type on a dark panel: unreadable if the backdrop is dropped."""
    r = process(capture_page(COVER, 3))
    html, text = r.rendered.html, r.rendered.text
    return [
        ("integrity holds", r.integrity_ok),
        ("keeps the leading heading", text.strip().startswith("About the")),
        ("reaches the end of the page", "career fulfillment" in text),
        ("carries the dark backdrop", "background-color:#222e65" in html),
        ("splits the three list items", html.count("<li") >= 3),
    ]


def case_rotated_table():
    """A ruled table on a 90-degree rotated page, read column-major by Preview."""
    if not BANK.exists():
        return [("bank statement present", True)]
    r = process(capture_page(BANK, 0))
    return [
        ("integrity holds", r.integrity_ok),
        ("recovers the transaction table", r.tables >= 1),
        ("table is a real grid", r.rendered.html.count("<td") >= 40),
        # This one the document does draw, so it must say so.
        ("a ruled table declares its border",
         'border="1"' in r.rendered.html),
        ("cells are tab separated for spreadsheets", "\t" in r.rendered.text),
    ]


def case_resume():
    """Tab-stop layout: bold headings with roman dates set to the right."""
    path = newest_resume()
    if path is None:
        return [("resume present", True)]
    r = process(capture_page(path, 0))
    html = r.rendered.html
    lines = [l for l in r.rendered.text.split("\n") if l.strip()]
    tabbed = [l for l in lines if "\t" in l]
    items = html.split("<li")[1:]
    paras = re.findall(r"<p[^>]*>", html)
    centred = [p for p in paras if "text-align:center" in p]
    return [
        ("integrity holds", r.integrity_ok),
        ("bullets become real list items", html.count("<li") >= 8),
        (
            "list markup supplies the bullet, not the text",
            not any(">•" in item or "> •" in item for item in items),
        ),
        (
            "dropped markers are accounted for",
            all(c in "•\t •-–—0123456789.)abcdefghijklmnopqrstuvwxyz"
                for c in r.rendered.dropped_markers),
        ),
        ("dates are set at the right margin", "text-align:right" in html),
        # The name and the contact line are both centred on the page. Emitted as
        # a left indent they landed off centre, and the indent taken out of the
        # destination's width wrapped the contact line onto two.
        ("the centred header lines are centred", len(centred) >= 2),
        # Every line on this page that sits away from the left margin is a
        # centred one, so any indent left in the output is a centring that was
        # read as an indent instead -- which is exactly what wrapped the contact
        # line. Stated as the absence of the mechanism, not as a property of the
        # paragraphs that got it right, or it passes when there are none.
        ("no line is placed by an indent", "margin-left" not in html),
        # Google Docs separates every adjacent pair of tables with a paragraph of
        # its own, which put a blank line between an employer and its job title.
        ("no two tab-stop tables are left adjacent", "</table><table" not in html),
        # `border:none` is the weakest value under border-collapse and loses to
        # the destination's own default, so a tab-stop table arrived as a drawn
        # grid. Nothing here is a grid the document drew.
        (
            "every table on this page declares no border",
            all('border="0"' in t for t in re.findall(r"<table[^>]*>", html)),
        ),
        (
            "and says so in a form border-collapse cannot override",
            "border:none" not in html.replace("border:none;border-top", ""),
        ),
        (
            "consecutive tab-stop pairs share one table",
            html.count("<tr") > html.count("<table"),
        ),
        # Reported 2026-08-07: in Google Docs the dates stop about 20pt short of
        # the margin the bullets beside them reach, while the left column starts
        # flush. Every cell here already says `padding:0`; 20pt is four of the
        # 0.069in Docs pads a cell with by default, so it is substituting its own
        # for ours. This is the legacy lever, written for the same reason as
        # `border="0"`. **Unverified in Docs** -- WebKit honours `padding:0`
        # already, so rendering shows nothing either way.
        (
            "a borderless stop-row table asks for no cell padding, both ways",
            all('cellpadding="0"' in t for t in re.findall(r"<table[^>]*>", html))
            and "padding:0" in html,
        ),
        ("keeps tab-stop pairs on one line", any("\t" in l for l in lines)),
        ("does not strand a bullet", not any(l.strip() == "•" for l in lines)),
        ("states weight explicitly", "font-weight:normal" in html),
        ("emphasis stays a minority", bold_fraction(r) < 0.35),
        ("tab-stop lines do not swallow the next line", all(l.count("\t") <= 1 for l in tabbed)),
        (
            "a bold label starts its own line",
            sum(1 for l in lines if l.split(":")[0].isupper() or ":" in l[:24]) >= 3,
        ),
    ]


def newest_resume(*needles: str) -> Path | None:
    """The newest résumé in Downloads, optionally one containing given text.

    The résumé is rewritten every few days, and a case anchored to a sentence
    in it goes red the next time that sentence is edited out -- which reads as
    a code regression and is not one. Where a case needs particular content,
    it names it and takes the newest revision that still has it.
    """
    resumes = sorted(
        glob.glob(str(DOWNLOADS / LOCAL_NAMES.get("resume_glob", "*Resume*.pdf"))),
        key=lambda p: Path(p).stat().st_mtime,
        reverse=True,
    )
    for path in resumes:
        if not needles:
            return Path(path)
        try:
            raw = "".join(r.text for r in extract_runs(fitz.open(path), 0))
        except Exception:
            continue
        if all(n in raw for n in needles):
            return Path(path)
    return None


def case_partial_selection():
    """A selection ending part-way down a list, reported in the file's order.

    Three separate failures met here, all visible in one paste. The application
    reports what lies between the drag's endpoints *in the order the file stores
    them*, and this file -- like every Word document -- stores each bullet after
    the text it introduces. So the last item's bullet falls past the end of the
    selection and never arrives, which used to leave that item a bare paragraph
    while every item above it was a list item.
    """
    path = newest_resume("EDUCATION", "poll to update themselves")
    if path is None:
        return [("a resume carrying this case is present", False)]

    doc = fitz.open(str(path))
    raw = "".join(r.text for r in extract_runs(doc, 0))
    start = raw.find("EDUCATION")
    end = raw.find("poll to update themselves") + len("poll to update themselves")

    cap = Capture(
        text=raw[start:end],
        document=path,
        app_name="Preview",
        layers=["document", "accessibility"],
    )
    r = process(cap)
    html, text = r.rendered.html, r.rendered.text
    lines = [l for l in text.split("\n") if l.strip()]
    items = [l for l in lines if l.startswith("• ")]
    # The document's own face, before the generic fallback. Escaped, so the
    # apostrophes around it arrive as &#x27; -- matching on ";" instead would
    # stop inside that entity and find one value however many there are.
    families = set(re.findall(r"font-family:&#x27;([^&]+)&#x27;", html))

    return [
        ("integrity holds", r.integrity_ok),
        ("the capture is fast", r.elapsed < 1.0),
        # 1. The rule under each section heading is part of the document.
        ("section rules are reproduced", html.count("<hr") == 2),
        # 2. A wrapped line beginning on an emphasised word is not a new
        #    paragraph: "...through root cause / analysis and shrinking..."
        ("a wrapped line is not split at emphasis", "root cause" in " ".join(
            i for i in items if "and shrinking the monitoring agent" in i
        )),
        ("no orphaned continuation line", not any(
            l.startswith("analysis and shrinking") for l in lines
        )),
        # 3. Every bullet in the selection is a list item, including the last,
        #    whose marker the application never reported.
        ("every bulleted item is a list item", html.count("<li") == 6),
        ("the final item keeps its bullet", any(
            i.startswith("• Shrank fleet-wide") for i in items
        )),
        ("no item is left as a bare paragraph", not any(
            l.startswith("Shrank fleet-wide") for l in lines
        )),
        # One typeface must reach the destination under one name.
        ("one family name per typeface", len(families) == 1),
        # A selection's own extent is the only column there is, and this one
        # holds nothing centred. Symmetry has to be measured against margins the
        # selection actually reaches, or a short line near the middle of a narrow
        # drag reads as centred and moves.
        ("nothing in a body selection is centred", "text-align:center" not in html),
    ]


def case_side_by_side_blocks():
    """Two blocks set side by side, read as one interleaved stream.

    Reported on a remittance stub: the payee block sits at the left, the amounts
    block at the right, and reading by baseline alone put "Customer Name:
    ABSECON CITY PUBLIC SCHOOL DISTRICT" between "Due Date" and "Taxes", and the
    PO number between "Taxes" and "Shipping/Handling". That is not a layout
    error -- it changes what the document says.

    The corridor between the two blocks is 130pt wide, but the heading centred
    above them both sits inside it, so judged over the whole selection there is
    no corridor at all. It is only visible over the range of y where nothing
    crosses.
    """
    if not REMITTANCE.exists():
        return [("remittance stub present", True)]

    doc = fitz.open(str(REMITTANCE))
    index = PageIndex(order_variants(doc, 0)[0])
    start = index.raw.find("tear along")
    end = index.raw.find("19182-5640")
    if start < 0 or end < 0:
        return [("remittance stub has the expected text", False)]
    r = process(
        Capture(
            text=index.raw[start:end + len("19182-5640")],
            document=REMITTANCE,
            app_name="Preview",
            layers=["document", "accessibility"],
        )
    )
    lines = [l for l in r.rendered.text.split("\n") if l.strip()]

    def at(needle):
        for i, l in enumerate(lines):
            if needle in l:
                return i
        return -1

    payee = [at("Customer Name:"), at("and PO Number"), at("Make Checks"),
             at("Payable To:"), at("PO BOX 825640"), at("PHILADELPHIA")]
    amounts = [at("Taxes :"), at("Shipping/Handling"), at("Invoice Amount"),
               at("Balance DUE"), at("Remittance Amount")]
    return [
        ("integrity holds", r.integrity_ok),
        ("the capture is fast", r.elapsed < 1.0),
        ("every expected line is present", all(i >= 0 for i in payee + amounts)),
        # The payee block reads as one run, not scattered through the amounts.
        (
            "the payee block is contiguous",
            sorted(payee) == list(range(min(payee), min(payee) + len(payee))),
        ),
        (
            "no payee line falls inside the amounts block",
            max(payee) < min(amounts) or min(payee) > max(amounts),
        ),
        # The specific reported symptom, named.
        (
            "the customer name does not land between Due Date and Taxes",
            not (at("Due Date") < at("Customer Name:") < at("Taxes :")),
        ),
        ("no table is invented", r.tables == 0),
        ("nothing on the stub is drawn as a grid",
         all('border="0"' in t for t in re.findall(r"<table[^>]*>", r.rendered.html))),
    ]


def case_page_border_lattice():
    """A page border read as a cell edge, chaining unrelated grids into one.

    The invoice's line-item grid ends at the tear-off rule. But the page border
    at x=16.5 runs from the top of that grid straight down through the rule and
    into the remittance box below it, and one vertical spanning two horizontals
    was enough to join them. The result was a four-row table whose last two rows
    were the perforation notice and the "REMITTANCE STUB" heading -- content
    that belongs to no table at all.

    A cell is bounded on both sides, so joining two rules takes two verticals.
    """
    if not REMITTANCE.exists():
        return [("remittance stub present", True)]
    r = process(capture_page(REMITTANCE, 0))
    html = r.rendered.html
    cells = [
        re.sub(r"<[^>]+>", "", c)
        for c in re.findall(r"<td[^>]*>((?:(?!</td>).)*)</td>", html, re.S)
    ]
    return [
        ("integrity holds", r.integrity_ok),
        ("the capture is fast", r.elapsed < 1.0),
        ("the line-item grid is still a table", r.tables >= 1),
        # The two that were swallowed.
        (
            "the perforation notice is not a table cell",
            not any("tear along this perforation" in c for c in cells),
        ),
        (
            "the remittance heading is not a table cell",
            not any("REMITTANCE STUB" in c for c in cells),
        ),
        ("both are still present in the output",
         "tear along this perforation" in r.rendered.text
         and "REMITTANCE STUB" in r.rendered.text),
    ]


def case_spreadsheet_profile():
    """The same selection laid out for a grid instead of for a page.

    A sheet wants cells. The document form joins blocks with a blank line, which
    left every other row of the sheet empty, and its dividers and list markup
    mean nothing in a grid at all.

    The strong check is the last one: the grid must say *exactly* what the
    document form says. Only the shape may differ, never the characters.
    """
    if not BANK.exists():
        return [("bank statement present", True)]
    from collections import Counter

    from switch.emit import html_text
    from switch.model import fold

    # Through the daemon's own entry point, not only through process(): the
    # hotkey is what the user actually presses, and a profile that never
    # reaches run_capture is a profile that does not exist.
    from switch import daemon as daemon_mod

    log = daemon_mod.Log(Path("/dev/null"), echo=False)
    fixed = capture_page(BANK, 0)
    original_capture = daemon_mod.capture
    daemon_mod.capture = lambda *a, **k: fixed
    try:
        through_daemon, _, _ = daemon_mod.run_capture(False, log, "spreadsheet")
        doc_daemon, _, _ = daemon_mod.run_capture(False, log, "document")
    finally:
        daemon_mod.capture = original_capture

    doc = process(capture_page(BANK, 0))
    r = process(capture_page(BANK, 0), profile="spreadsheet")
    html = r.rendered.html
    rows = r.rendered.text.split("\n")
    trs = re.findall(r"<tr>(.*?)</tr>", html, re.S)
    widths = [len(re.findall(r"<td[^>]*>", tr)) for tr in trs]

    daemon_rows = through_daemon.rendered.text.split("\n")
    return [
        ("integrity holds", r.integrity_ok),
        ("no row is blank", all(row.strip() for row in rows)),
        # The hotkey path, and the two profiles actually differing on it.
        (
            "the daemon's own path produces the grid",
            all(row.strip() for row in daemon_rows) and len(daemon_rows) > 20,
        ),
        (
            "and the document profile still does not",
            any(not row.strip() for row in doc_daemon.rendered.text.split("\n")),
        ),
        (
            "a distinct hotkey selects the spreadsheet profile",
            # `.get`, so removing the binding fails this check rather than
            # raising out of the whole case -- an assertion that explodes is not
            # an assertion that went red.
            daemon_mod.PROFILE_FOR_KEY.get(daemon_mod.KEY_S) == "spreadsheet"
            and daemon_mod.PROFILE_FOR_KEY.get(daemon_mod.KEY_C) == "document",
        ),
        ("the html and the text agree on how many rows", len(trs) == len(rows)),
        (
            "and on how many cells each row has",
            widths == [row.count("\t") + 1 for row in rows],
        ),
        # The transaction grid is what a sheet is actually for.
        (
            "the transaction table keeps its seven columns",
            sum(1 for w in widths if w == 7) >= 10,
        ),
        # Page furniture has no meaning in a grid.
        (
            "no document furniture reaches the sheet",
            "<hr" not in html and "<li" not in html and "<p " not in html,
        ),
        (
            "the grid says exactly what the document form says",
            Counter(fold(html_text(html)))
            == Counter(fold(html_text(doc.rendered.html)))
            + Counter(fold(doc.rendered.dropped_markers)),
        ),
    ]


def case_banded_table():
    """A table drawn in fills rather than strokes, on a tinted page.

    Reported as a paste that lost both: the two checklists arrived as a stack of
    loose paragraphs, and the near-white type of each dark header row was
    repainted onto the page's own pale tint, where it could not be read at all.
    """
    r = process(capture_page(COVER, 1))
    html = r.rendered.html
    rows = rows_of(html)
    header = cell_holding(html, "IS YOUR COVER LETTER") or ""
    fills = set(re.findall(r"background-color:(#[0-9a-f]{6})", html))
    return [
        ("integrity holds", r.integrity_ok),
        ("both checklists are tables", r.tables == 2),
        # A banded table draws its rows in colour and has no rules at all.
        ("a banded table declares no border",
         all('border="0"' in t for t in re.findall(r"<table[^>]*>", html))),
        ("every row is a real grid row", len(rows) == 12),
        ("each row has the question and both answer cells",
         all(len(cells) == 3 for cells in rows)),
        # The failure that made this unreadable: pale type on the page tint.
        ("the dark header keeps its own backdrop",
         "background-color:#222e65" in header),
        ("the header is not painted with the page tint",
         "#edcf54" not in header),
        ("row bands are reproduced, not flattened to one colour", len(fills) >= 4),
        # The fills this page declares are pale blue and off-white; the page
        # composites them and draws ochre. What the reader sees is the answer.
        ("bands carry the colour the page draws, not the one it declares",
         "#eed670" in fills and "#f8f7f3" not in fills),
        ("a banded table is not given borders it does not have",
         "1px solid" not in html),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


def case_table_cells():
    """A ruled table whose cells hold bulleted lists and underlined headings.

    Three failures met in one document: the table broke in two at the first cell
    containing an underlined word, its tallest row was dropped out of the table
    entirely, and every cell holding a list arrived as one paragraph with the
    bullets -- unrenderable Symbol-font codepoints -- collected at its front.
    """
    if not CIRCULAR.exists():
        return [("circular present", True)]
    r = process(capture_page(CIRCULAR, 0))
    html, text = r.rendered.html, r.rendered.text
    saturday = cell_body(html, "Dress Rehearsal")
    underlined = re.findall(r"<u>(?:<[^>]+>)*([^<]*)", html)
    return [
        ("integrity holds", r.integrity_ok),
        ("the schedule is one table, not two fragments", r.tables == 1),
        # Counted inside the *ruled* table -- a stray line re-wrapped in a
        # borderless stop row still has <tr>s, and counting those let this pass
        # with the schedule's tallest row dropped.
        ("no row falls out of the table",
         sum(t.count("<tr") for t in
             re.findall(r'<table border="1".*?</table>', html, re.S)) >= 8),
        ("a cell holding a list renders it as a list",
         html.count("<li") >= 9),
        # Sorting a row's lines by x alone put all three bullets ahead of all
        # three sentences, so the cell read as three markers then three texts.
        ("a cell's items keep their order down the page",
         [re.sub(r"<[^>]+>", "", i)[:14]
          for i in re.findall(r"<li[^>]*>(.*?)</li>", saturday, re.S)]
         == ["School Working", "Dress Rehearsa", "Timings : 8:00"]),
        ("no unrenderable glyph reaches the output",
         not unrenderable(html) and not unrenderable(text)),
        # A row boundary sits exactly where the last line of a cell would want an
        # underline, and every one of them used to be read as one.
        ("underlines are the document's own, not the table's row rules",
         sorted(u.strip() for u in underlined)
         == ["Annual Function", "Handing over of students"]),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


def case_ordered_list():
    """A numbered list must not arrive as bullets.

    The marker is dropped so the list markup can draw its own -- which is right
    for a bullet, since it says nothing beyond "this is an item", and wrong for
    a number, which renumbers the document in a way no reader can detect.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Termination clauses", fontname="helv", fontsize=13)
    for offset, line in enumerate(
        ["3. Notice must be given in writing.",
         "4. Either party may terminate.",
         "5. Refunds are not payable."]
    ):
        page.insert_text((72, 130 + offset * 18), line, fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "ordered.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 0))
    html, text = r.rendered.html, r.rendered.text
    return [
        ("integrity holds", r.integrity_ok),
        ("a numbered list is an ordered list", "<ol" in html),
        ("it is not turned into bullets", "<ul" not in html),
        ("it resumes at the document's own number", 'start="3"' in html),
        ("the plain form keeps the numbers, not bullets",
         "3. Notice" in text and "• Notice" not in text),
    ]


def case_numbered_heading():
    """A numbered section heading is not a numbered list.

    Reported on `STAT 310 Syllabus Spring 2026.pdf`: "1. COURSE DESCRIPTION"
    arrived a quarter-inch right of the paragraph under it, while the document
    sets both at exactly 72.00pt. Every other block carries the indent the page
    states; a list carries the destination's instead, and the list branch of
    `_classify` returned before the heading test could ever run.

    The geometry is stated here rather than shipped in a binary, because that is
    the whole point of the case: the number and its words are set at 14pt over
    an 11pt page, and the list below is set at 11pt, so only the type tells them
    apart. The number is inserted as its own piece at its own x, which is how a
    real document sets a hanging section number -- and what makes the two halves
    of the line separately measurable.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page()
    # A numbered heading: number and words both above body size, flush with the
    # body text below it -- the syllabus's own arrangement.
    page.insert_text((72, 100), "1.", fontname="helv", fontsize=14)
    page.insert_text((99, 100), "Course Description", fontname="helv", fontsize=14)
    for offset, line in enumerate(
        ["This is a calculus-based introduction to probability and",
         "statistics. Broadly, the topics covered will include the",
         "following, and more detail is given in the schedule below."]
    ):
        page.insert_text((72, 126 + offset * 15), line, fontname="helv", fontsize=11)
    # A real numbered list on the same page, set at body size, with its number
    # as its own piece too -- so only the size can tell it from the heading.
    for offset, (num, rest) in enumerate(
        [("3.", "Notice must be given in writing."),
         ("4.", "Either party may terminate the agreement."),
         ("5.", "Refunds are not payable after the first week.")]
    ):
        y = 200 + offset * 16
        page.insert_text((72, y), num, fontname="helv", fontsize=11)
        page.insert_text((90, y), rest, fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "numbered_heading.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 0))
    html, text = r.rendered.html, r.rendered.text
    items = re.findall(r"<li[^>]*>(.*?)</li>", html, re.S)
    return [
        ("integrity holds", r.integrity_ok),
        ("the numbered heading is not a list item",
         not any("Course Description" in i for i in items)),
        ("its number is not redrawn by a list", "1. Course Description" in text),
        ("the list beside it is still a list", "<ol" in html and len(items) == 3),
        ("that list still resumes at the document's number", 'start="3"' in html),
        # The heading and the paragraph under it are both at the page's left
        # margin, so nothing in the emitted page is placed by an indent. Same
        # assertion the resume case makes, and the one the user was looking at.
        ("no line is placed by an indent", "margin-left" not in html),
    ]


def _list_depth(html: str) -> tuple[int, int]:
    """(lists opened inside another list, deepest nesting) in some markup."""
    depth = deepest = nested = 0
    for m in re.finditer(r"<(?:ol|ul)\b|</(?:ol|ul)>", html):
        if m.group(0).startswith("</"):
            depth -= 1
        else:
            if depth > 0:
                nested += 1
            depth += 1
            deepest = max(deepest, depth)
    return nested, deepest


def case_nested_lists():
    """An outline must arrive as an outline, not as lists laid end to end.

    Reported 2026-08-07 against the constitution's page 5, which is a four-level
    outline -- `5.` at x=90, `a.` at 126, `i.` at 150, `1.` at 198. Every
    sub-item pasted at the same indent as the heading it belongs to, and its
    `a. b. c.` arrived as `1. 2. 3.`, because a destination that styles a list
    by its nesting level sees one level and applies one style. Both clipboard
    flavours were correct in isolation -- the HTML asked for `type="a"` and the
    RTF carried `\\listtext a` -- which is why this is about depth and not about
    the marker.

    Built rather than shipped, so the geometry the rule turns on is stated here
    instead of hidden in a binary: three indents, and a wrapped line that hangs
    further in than the item it belongs to without being deeper than it.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page()
    rows = [
        (90, "5. Duties of the Treasurer"),
        (126, "a. Manage club finances and do proper analyses to determine"),
        (144, "spending habits for events;"),          # a wrap, not a level
        (126, "b. Establish a system for accounting for all expenses;"),
        (150, "i. including the equivalent return on those investments"),
        (90, "6. Duties of the Freshman Representative"),
        (126, "a. Gain experience of the administration of the Club;"),
    ]
    for offset, (x, line) in enumerate(rows):
        page.insert_text((x, 100 + offset * 18), line, fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "outline.pdf"
    doc.save(str(path))

    whole = process(capture_page(path, 0))
    nested, deepest = _list_depth(whole.rendered.html)

    # The reported case was a *drag*, and its first item's parent was outside
    # the selection -- which is the half of this that the page has to answer.
    part = capture_between(path, 0, "a. Manage club finances", "for all expenses;")
    part_html = process(part).rendered.html if part else ""
    part_nested, part_deepest = _list_depth(part_html)

    return [
        ("integrity holds", whole.integrity_ok),
        ("the outline nests", nested >= 2),
        ("it reaches three levels", deepest >= 3),
        # Four distinct indents appear in the source and exactly three are
        # levels; the fourth is the wrap at x=144. This is a ceiling, so it
        # only means anything beside the floor above it -- together they pin
        # the depth to exactly 3. It stays because the wrap is excluded by
        # something easy to lose: depth is read from `lines[0]`, and a later
        # change reading the block's own left edge would put it at 4.
        ("a wrapped line is not a level", deepest == 3),
        ("the letters survive in the plain form",
         "a. Manage" in whole.rendered.text and "1. Manage" not in whole.rendered.text),
        # Without the page's own answer this drag has no ancestor at all and
        # every item comes out at the top level, which is the reported paste.
        ("a drag below its parent still nests", part_deepest >= 2),
        ("the scaffolding draws no marker of its own",
         len(re.findall(r"<ul[^>]*list-style:none", part_html)) == part_deepest - 1
         and "<li style=\"list-style:none" not in part_html),
        ("the scaffolding adds no characters",
         "5." not in process(part).rendered.text if part else True),
    ] + _nested_across_a_page_break()


def _nested_across_a_page_break():
    """A list does not stop at a page break.

    Reported 2026-08-07: the constitution's `e.` is the first line of page 6 and
    the level that owns it is the last thing on page 5, so measured inside its
    own page it was the shallowest list item there and pasted flush left, while
    the `c.` and `d.` it belongs beside stayed indented on the page before.
    """
    import tempfile

    doc = fitz.open()
    first = doc.new_page()
    for offset, (x, line) in enumerate(
        [(90, "6. Duties of the Freshman Representative"),
         (126, "c. Serve under the Events Chairs;"),
         (126, "d. Design and implement a bonding event; and")]
    ):
        first.insert_text((x, 100 + offset * 18), line, fontname="helv", fontsize=11)
    second = doc.new_page()
    second.insert_text((126, 100), "e. Hold an event engaging students in COMP 182.",
                       fontname="helv", fontsize=11)
    second.insert_text((90, 130), "7. Duties of the Publicist",
                       fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "across.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 1))
    nested, deepest = _list_depth(r.rendered.html)
    # `e.` is the 5th item of a list that began on the page before, so it is
    # both indented and numbered from where that list had got to.
    return [
        ("a list item continues its level across a page break", deepest >= 2),
        ("and resumes at its own letter", 'start="5"' in r.rendered.html),
        ("the page break invents no characters", r.integrity_ok),
    ]


def case_inherited_formatting():
    """Nothing may be left for the destination to supply from the cursor.

    A pasted fragment inherits every property the markup is silent about. Weight
    and slant were stated for that reason already; colour was not, because it was
    emitted only when non-zero -- so black body text, the commonest case in every
    document, said nothing at all and arrived in whatever colour the caret was
    carrying. Reported 2026-08-07 against Google Docs, which keeps formatting
    active at the insertion point.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Ordinary black body text set in roman.",
                     fontname="helv", fontsize=11)
    page.insert_text((72, 120), "A second line, also unremarkable.",
                     fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "plain.pdf"
    doc.save(str(path))

    html = process(capture_page(path, 0)).rendered.html
    blocks = [b for b in re.findall(r"<(?:p|li)\b[^>]*>", html) if "list-style:none" not in b]
    if not blocks:
        return [("a block was emitted", False)]
    return [
        # Alignment is deliberately NOT in this list: `_alignment` says
        # nothing when the document states nothing, and defaulting it asserts
        # a position that was never measured.
        ("colour is stated even when it is black",
         all("color:#000000" in b for b in blocks)),
        ("weight is stated", all("font-weight:normal" in b for b in blocks)),
        ("slant is stated", all("font-style:normal" in b for b in blocks)),
        ("decoration is stated", all("text-decoration:none" in b for b in blocks)),
    ]


def case_partial_boundaries():
    """Partial selections through each new structure.

    A whole page contains everything by definition, so it cannot fail at a
    boundary. These stop part-way through a banded table, a ruled table's list
    cell, and a rotated transaction table.
    """
    checks = []
    jobs = [
        # label, file, page, first phrase, last phrase, does the page paint?
        ("banded table", COVER, 1,
         "How does your experience", "Free of spelling and grammar errors?", True),
        ("list inside a cell", CIRCULAR, 0,
         "Dress Rehearsal", "Food will be provided in school.", False),
        ("rotated ruled table", BANK, 0, "03 Dec 2024", "MONEY TRANSFER", False),
    ]
    for label, path, pageno, first, last, painted in jobs:
        if not path.exists():
            continue
        cap = capture_between(path, pageno, first, last)
        if cap is None:
            checks.append((f"{label}: anchors found", False))
            continue
        r = process(cap)
        html, text = r.rendered.html, r.rendered.text
        checks.append((f"{label}: integrity holds", r.integrity_ok))
        checks.append((f"{label}: stays fast", r.elapsed < 1.0))
        checks.append(
            (f"{label}: no unrenderable glyph", not unrenderable(html + text))
        )
        # A backdrop is stated where the page paints one and nowhere else --
        # inventing a fill is as wrong as dropping one.
        checks.append(
            (f"{label}: backdrop stated exactly where the page paints one",
             ("background-color" in html) == painted)
        )
    # The banded table loses its answer columns when they fall outside the drag,
    # and must then be flat rather than a one-column grid invented from nothing.
    r = process(capture_between(COVER, 1, "How does your experience",
                                "Free of spelling and grammar errors?"))
    fills = set(re.findall(r"background-color:(#[0-9a-f]{6})", r.rendered.html))
    checks.append(("a partial band keeps its row colours", len(fills) >= 3))
    checks.append(("no column is invented from a partial band", r.tables == 0))
    return checks


def _pua_faces(doc, pageno) -> set:
    """The font names that private-use glyphs on this page are set in."""
    faces = set()
    try:
        data = doc[pageno].get_text("dict")
    except Exception:
        return faces
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if unrenderable(span.get("text", "")):
                    faces.add(span.get("font", ""))
    return faces


def symbol_pages() -> tuple:
    """Three kinds of page carrying private-use glyphs, sought out on this machine.

    Scanned rather than fixed, because which documents are on a machine is an
    accident. All three are needed, and they have different outcomes:

      marker   Symbol glyphs opening a line -- the list markup draws its own.
      content  Symbol glyphs mid-line -- decoded to what Symbol says they are.
      foreign  glyphs from a face whose encoding is *not* published, which is
               the half of the rule that must still be preserved and reported.

    `foreign` is returned as None when this machine has no such page, and the
    caller says so in the check name rather than passing on an absence.
    """
    marker = content = foreign = None
    for name in sorted(glob.glob(str(DOWNLOADS / "*.pdf"))):
        if marker and content and foreign:
            break
        try:
            doc = fitz.open(name)
        except Exception:
            continue
        for pageno in range(min(doc.page_count, 2)):
            try:
                text = doc[pageno].get_text()
            except Exception:
                continue
            if len(unrenderable(text)) < 3:
                continue
            faces = _pua_faces(doc, pageno)
            if faces and not all(is_symbol_font(f) for f in faces):
                if foreign is None:
                    foreign = (Path(name), pageno)
                continue
            # A glyph with words before it on its line is content; one that opens
            # a line is a marker.
            embedded = any(
                re.search(r"\S[ \t]*[\ue000-\uf8ff]", line)
                for line in text.split("\n")
            )
            if embedded and content is None:
                content = (Path(name), pageno)
            elif not embedded and marker is None:
                marker = (Path(name), pageno)
    return marker, content, foreign


def case_symbol_font():
    """Pages whose glyphs come from Symbol, or from a face like Wingdings.

    A private-use codepoint means "the glyph at this position in whatever font
    was left behind in the PDF", and outside that font it is an empty box. What
    can be done about it depends entirely on the face:

    **Symbol's encoding is published.** It is the same in every implementation
    and every glyph in it has a settled Unicode equivalent -- 0xB4 *is* U+00D7
    MULTIPLICATION SIGN. Writing the real character is recovering what the
    document says, not inventing a substitute for it, so it is decoded.

    **Wingdings and its kind are arbitrary.** Their codepoints mean whichever
    dingbat that face draws, nothing is settled, and a substitute really would
    change what the document says. Those travel unchanged and the loss is
    reported instead of hidden (SR-1, SR-2).

    A glyph opening a line is a marker either way: the list markup draws its own
    and the character is enumerated in `dropped_markers`.
    """
    marker, content, foreign = symbol_pages()
    checks = []

    for label, hit in (("markers", marker), ("content", content)):
        if hit is None:
            checks.append((f"no page here uses Symbol as {label}", False))
            continue
        path, pageno = hit
        r = process(capture_page(path, pageno))
        doc = fitz.open(str(path))          # held: the page dies with it
        source = doc[pageno].get_text()
        # What Symbol says each of the page's glyphs is. Asserted directly
        # rather than as a count, so a decode that produced the wrong character
        # fails just as loudly as one that dropped it.
        want = [
            SYMBOL_TO_UNICODE.get(ord(c) - SYMBOL_PUA_BASE, c)
            for c in unrenderable(source)
        ]
        have = r.rendered.text + r.rendered.dropped_markers
        checks += [
            (f"{label} ({path.name}): integrity holds", r.integrity_ok),
            (f"{label}: every glyph arrives as the character Symbol says it is",
             all(have.count(c) >= want.count(c) for c in set(want))),
            (f"{label}: none is left as a private-use codepoint",
             not unrenderable(r.rendered.text)),
            (f"{label}: and nothing is reported as unrenderable",
             not any("symbol font" in w for w in r.warnings)),
        ]

    if marker is not None:
        path, pageno = marker
        html = process(capture_page(path, pageno)).rendered.html
        checks += [
            ("a symbol bullet becomes a real list item", html.count("<li") >= 3),
            ("no symbol glyph is left as a marker character",
             not any(
                 unrenderable(re.sub(r"<[^>]+>", "", item)[:1])
                 for item in re.findall(r"<li[^>]*>(.*?)</li>", html, re.S)
             )),
        ]

    # The other half of the rule. Absence is stated, never passed over: an
    # assertion over "whatever is on this machine" proves nothing until the case
    # is known to be present.
    # Which faces are decoded, asserted directly and unconditionally. It is the
    # whole of what keeps a barcode or a dingbat from being rewritten as Greek,
    # and "SymbolicIcons" -- a real subsetted icon face -- begins with the same
    # six letters as the one font whose encoding is published.
    checks.append(
        ("only Symbol is decoded; a face with an arbitrary encoding is not",
         is_symbol_font("SymbolMT")
         and is_symbol_font("ABCDEF+Symbol-Regular")
         and is_symbol_font("", "symbol")
         and not is_symbol_font("Wingdings-Regular")
         and not is_symbol_font("ZapfDingbats")
         and not is_symbol_font("ABCDEF+SymbolicIcons"))
    )

    if foreign is None:
        # Said plainly rather than passed over: an assertion about "whatever is
        # on this machine" proves nothing until the case is known to be here.
        checks.append(
            ("no page here uses an unpublished encoding, so the preserved-and-"
             "reported half of the rule is untested", False)
        )
    else:
        path, pageno = foreign
        r = process(capture_page(path, pageno))
        checks += [
            (f"foreign ({path.name}): integrity holds", r.integrity_ok),
            ("a glyph from an unpublished encoding is preserved, not substituted",
             len(unrenderable(r.rendered.text)) > 0),
            ("and the fact that it will not render is reported",
             any("symbol font" in w for w in r.warnings)),
        ]
    return checks


def case_equation():
    """A formula whose every glyph is a positioned line of its own.

    An equation editor does not write "x" and its subscript "1" as one line; it
    writes two, at two baselines, in two sizes, and it writes them in whatever
    order suits it -- here every superscript first, then every subscript, then
    every base. Read as ordinary lines they become one paragraph per glyph, in
    storage order, and the geometric mean pasted as

        Geometric Mean = n 1 2 3 nx x x ...... x

    which is not a layout error but a change to what the document says. Two
    rules recover it: a smaller piece riding inside the vertical band of the
    text beside it is a script of that text, and a piece that merely abuts its
    neighbour is still on the same line as it.
    """
    if not EQUATION.exists():
        return [(f"skipped: {EQUATION.name} is not on this machine", False)]

    # Anchored on text that reads the same whether or not Symbol is decoded --
    # an anchor written in one encoding vanishes under a mutation that restores
    # the other, and the case then reports "not found" instead of failing.
    raw = "".join(r.text for r in extract_runs(fitz.open(str(EQUATION)), 1))
    start = raw.find("Geometric Mean")
    end = raw.find("4.", start)
    if start < 0 or end < 0:
        return [("skipped: the formula was not found in the file", False)]
    cap = Capture(
        text=raw[start:end],
        document=EQUATION,
        app_name="Preview",
        layers=["document", "accessibility"],
    )
    r = process(cap)
    html, text = r.rendered.html, r.rendered.text

    # Where each base and its own subscript land, in the plain form.
    bases = ["x1", "x2", "x3", "xn"]
    positions = [text.find(b) for b in bases]

    # The same formula, captured as a whole page. Rows are banded on where a
    # line's box starts, and a subscript's box starts half its own size lower,
    # so on the page it landed in the row *beneath* its base -- every base on
    # one line and "1 2 3" on the next -- even though the drag read correctly.
    page = process(capture_page(EQUATION, 1))
    page_text = page.rendered.text

    return [
        ("whole page: integrity holds", page.integrity_ok),
        ("whole page: each subscript stays on its base's row",
         all(b in page_text for b in bases)),
        ("integrity holds", r.integrity_ok),
        ("every base keeps its own subscript", all(p >= 0 for p in positions)),
        ("and they run in the document's order",
         all(p >= 0 for p in positions) and positions == sorted(positions)),
        # A script is not a word of its own. Read as one, "x" and its subscript
        # arrive as "x 1" -- two tokens where the document has one.
        ("nothing separates a base from its script",
         not re.search(r"x[ \t]+[\dn]\b", text)),
        # A subscript is smaller and off the baseline, so left to itself it read
        # as a change of typeface and ended the paragraph. One line of the
        # document must arrive as one line.
        ("the formula arrives as one line", "\n" not in text.strip()),
        ("no tab stop is invented between adjacent glyphs", "\t" not in text),
        # 0.16pt of overlap with the "......" before it was enough for a lone
        # Symbol-font glyph to be read as a bullet opening a list.
        ("a multiplication sign is not read as a bullet", "<li" not in html),
        ("each subscript is rendered as one",
         html.count("vertical-align:sub") == 4),
        ("and the root's index stays a superscript",
         html.count("vertical-align:super") == 1),
        # The four multiplication signs are Symbol-font private-use glyphs.
        # Symbol's encoding is published, so U+F0B4 is not "something like a
        # multiplication sign" -- it is one, and it arrives as one.
        ("the multiplication signs arrive as real characters",
         text.count("×") == 4),
        ("no private-use codepoint reaches the destination",
         not unrenderable(text)),
        ("so nothing is reported as unrenderable", not r.warnings),
    ]


def case_degradation():
    """Missing or mismatched evidence must degrade, never corrupt."""
    checks = []
    r = process(Capture(text="hello there", app_name="Slack", layers=["accessibility"]))
    checks.append(("no source file yields plain text", r.rendered.text == "hello there"))

    r = process(
        Capture(
            text="THIS STRING IS NOT IN THE DOCUMENT AT ALL xyzzy",
            document=COVER,
            app_name="Preview",
        )
    )
    checks.append(
        ("absent selection is not fabricated", r.rendered.text.startswith("THIS STRING"))
    )

    r = process(Capture(text="", app_name="Preview"))
    checks.append(("empty selection yields nothing", not r.rendered.text.strip()))
    return checks


def case_corpus():
    """The invariant, across whatever happens to be on this machine."""
    random.seed(7)
    files = sorted(glob.glob(str(DOWNLOADS / "*.pdf")))
    random.shuffle(files)
    checked = failures = errors = glyphs = slow = 0
    indents = pixel_indents = centred = 0
    for path in files[:30]:
        try:
            doc = fitz.open(path)
        except Exception:
            continue
        for pageno in range(min(doc.page_count, 2)):
            try:
                index = PageIndex(order_variants(doc, pageno)[0])
                if len(index.raw) < 120:
                    continue
                cap = Capture(
                    text=index.raw,
                    document=Path(path),
                    app_name="Preview",
                    layers=["document", "accessibility"],
                )
                result = process(cap)
                checked += 1
                if not result.integrity_ok:
                    failures += 1
                # A symbol-font glyph used as content cannot be substituted
                # without changing what the document says, so it survives -- but
                # never as a list marker, and never unreported (SR-2).
                marker = any(
                    unrenderable(re.sub(r"<[^>]+>", "", item)[:1])
                    for item in re.findall(
                        r"<li[^>]*>(.*?)</li>", result.rendered.html, re.S
                    )
                )
                carried = unrenderable(result.rendered.text)
                told = any("symbol font" in w for w in result.warnings)
                if marker or (carried and not told):
                    glyphs += 1
                if result.elapsed >= 1.0:
                    slow += 1
                # Geometry is measured in points, and an indent written as `px`
                # lands a quarter short of where the document put it. Counted,
                # not merely asserted absent: over "whatever is on this machine"
                # a check for a bad unit proves nothing until the corpus is
                # known to contain indents at all.
                indents += len(re.findall(r"margin-left:", result.rendered.html))
                pixel_indents += len(
                    re.findall(r"margin-left:[\d.]+px", result.rendered.html)
                )
                # Centred *text*, specifically. Counting every
                # `text-align:center` counted the wrapper around a centred
                # image too, which `_alignment` has nothing to do with -- so
                # the check stayed green with alignment switched off entirely
                # and proved nothing about the mechanism it names.
                centred += sum(
                    "<img" not in body
                    for body in re.findall(
                        r"<p[^>]*text-align:center[^>]*>(.*?)</p>",
                        result.rendered.html,
                        re.S,
                    )
                )
            except Exception:
                errors += 1
    return [
        (f"{checked} pages keep content integrity", failures == 0),
        (f"{checked} pages process without error", errors == 0),
        (f"{checked} pages keep symbol glyphs out of markup and report them",
         glyphs == 0),
        (f"{checked} pages stay under a second", slow == 0),
        # The count trails the name so the name itself stays a stable prefix for
        # tests/mutation.py to match on, and so a corpus that contains none of
        # the case says so out loud rather than passing quietly.
        (f"indents are stated in points, not pixels ({indents} seen)",
         pixel_indents == 0),
        (f"centred lines are found across the corpus ({centred} seen)",
         centred > 0),
    ]


INVOICE = DOWNLOADS / "Invoice-GE9G1D4Z-0015.pdf"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _broken_map_fixture() -> Path | None:
    """The invoice with its embedded fonts' own cmaps repaired.

    The PDF's ToUnicode map still says U+0000 for the dashes and the plus, so
    extraction still reports them unknown -- but the font file now states what
    each glyph is, which is exactly the situation `glyphs.Resolver` rung 1
    exists for. Derived once from the Downloads invoice and kept.
    """
    path = FIXTURES / "broken_map_invoice.pdf"
    if path.exists():
        return path
    if not INVOICE.exists():
        return None
    import io

    from fontTools.ttLib import TTFont

    doc = fitz.open(str(INVOICE))
    for xref, *_ in doc.get_page_fonts(0):
        buf = doc.extract_font(xref)[3]
        if not buf:
            continue
        tt = TTFont(io.BytesIO(buf), fontNumber=0)
        for table in tt["cmap"].tables:
            if table.isUnicode():
                for code, gid in ((0x2D, 1374), (0x2013, 1375), (0x2B, 1441)):
                    table.cmap[code] = tt.getGlyphName(gid)
        out = io.BytesIO()
        tt.save(out)
        data = out.getvalue()
        # The descendant font's descriptor holds the font file stream.
        desc = doc.xref_get_key(xref, "DescendantFonts")[1]
        desc_xref = int(desc.strip("[] ").split()[0])
        fd = int(doc.xref_get_key(desc_xref, "FontDescriptor")[1].split()[0])
        ff = int(doc.xref_get_key(fd, "FontFile2")[1].split()[0])
        doc.update_stream(ff, data)
        doc.xref_set_key(ff, "Length1", str(len(data)))
    FIXTURES.mkdir(exist_ok=True)
    doc.save(str(path))
    return path


def case_unknown_glyphs():
    """Characters the file's ToUnicode map lost (Stripe writes U+0000)."""
    from switch import glyphs, infer
    from switch.config import SETTINGS

    if not INVOICE.exists() and not (FIXTURES / "broken_map_invoice.pdf").exists():
        return [("invoice present", True)]
    checks = []

    # Rung 1: the embedded font's own tables, no model anywhere near it.
    fixture = _broken_map_fixture()
    if fixture is not None:
        cap = capture_page(fixture, 0)
        checks.append(
            ("extraction still reports the characters unknown",
             cap.text.count("�") >= 7)
        )
        r = process(cap)  # inference off: rung 1 must carry it alone
        text = r.rendered.text
        checks += [
            ("integrity holds", r.integrity_ok),
            ("the hyphen is recovered from the font's own tables",
             "831-425-9504" in text),
            ("the en dash likewise", "Jun 11–Jul 11" in text),
            ("no replacement character reaches the destination",
             "�" not in text),
            ("no model was needed", r.inference_calls == 0
             and "glyph-recovery" in r.layers
             and "glyph-inference" not in r.layers),
        ]

    # An inkless advancing glyph is a space: Cambridge papers write their word
    # gaps as a glyph whose ToUnicode entry says U+0000.
    exam = DOWNLOADS / "0620_s17_qp_41.pdf"
    if exam.exists():
        cap = capture_page(exam, 1)
        checks.append(
            ("exam paper: extraction reports the gaps unknown",
             cap.text.count("�") + cap.text.count("\x00") >= 10)
        )
        r = process(cap)
        text = r.rendered.text
        checks += [
            ("exam paper: inkless advancing glyphs become spaces",
             "Define the terms" in text),
            ("exam paper: none is left as a placeholder",
             "�" not in text and "\x00" not in text),
        ]

    if not INVOICE.exists():
        return checks

    # Rung 2, offline: the model is a stub, the loop around it is real.
    saved_propose = glyphs.propose_character
    saved_adjudicate = infer.adjudicate
    saved_cache = glyphs.CACHE_PATH
    saved_key = SETTINGS.api_key
    try:
        glyphs.CACHE_PATH = Path("/tmp/switch-test-glyphs.json")
        glyphs.CACHE_PATH.unlink(missing_ok=True)
        SETTINGS.api_key = SETTINGS.api_key or "offline-stub"
        infer.adjudicate = lambda *a, **k: None  # keep the tests off the network

        # The model answers the plain ASCII form, as instructed. For the en
        # dash that answer fails the width gates, and the family fallback must
        # land on the member the glyph measures as.
        glyphs.propose_character = lambda png, settings=None: "-"
        r = process(capture_page(INVOICE, 0), allow_inference=True)
        text = r.rendered.text
        checks += [
            ("model rung: integrity holds", r.integrity_ok),
            ("model rung: the hyphens arrive as hyphens", "831-425-9504" in text),
            ("model rung: a look-alike answer lands on the member the glyph "
             "measures as", "Jun 11–Jul 11" in text),
            ("model rung: recovery is disclosed and names the model",
             any("identified by AI" in w for w in r.warnings)),
            ("model rung: a proposal outside the family stays rejected",
             text.count("�") == 1),  # the plus: "-" is no bar the plus can be
        ]

        # A partial selection crossing recovered characters (a whole page
        # cannot see a boundary failure).
        glyphs.CACHE_PATH.unlink(missing_ok=True)
        cap = capture_between(INVOICE, 0, "United States", "hi@cursor.com")
        if cap is not None:
            r = process(cap, allow_inference=True)
            checks.append(
                ("model rung: a partial selection recovers its characters too",
                 "831-425-9504" in r.rendered.text)
            )

        # A wrong answer must be rejected, not shipped (SR-1).
        glyphs.CACHE_PATH.unlink(missing_ok=True)
        glyphs.propose_character = lambda png, settings=None: "="
        r = process(capture_page(INVOICE, 0), allow_inference=True)
        checks += [
            ("a wrong answer is rejected, not shipped",
             r.rendered.text.count("�") == 7),
            ("and the failure is reported",
             any("no recoverable identity" in w for w in r.warnings)),
        ]

        # Inference off: unknowns survive, and the possibility is named.
        r = process(capture_page(INVOICE, 0))
        checks.append(
            ("without inference the loss is stated with the remedy",
             any("--allow-inference" in w for w in r.warnings))
        )
    finally:
        glyphs.propose_character = saved_propose
        infer.adjudicate = saved_adjudicate
        glyphs.CACHE_PATH = saved_cache
        SETTINGS.api_key = saved_key
    return checks


def case_stop_geometry():
    """A tab stop's position is geometry: pieces land at the document's own
    stops, not wherever the destination's default tabs put them."""
    if not INVOICE.exists():
        return [("invoice present", True)]
    r = process(capture_page(INVOICE, 0))
    html = r.rendered.html

    def row_of(needle: str) -> str:
        i = html.find(needle)
        if i < 0:
            return ""
        return html[html.rfind("<tr", 0, i): html.find("</tr>", i) + 5]

    def table_of(needle: str) -> str:
        i = html.find(needle)
        if i < 0:
            return ""
        return html[html.rfind("<table", 0, i): html.find("</table>", i) + 8]

    qty = row_of(">Qty<")
    lead = re.match(r'<tr><td[^>]*style="width:([\d.]+)%', qty)
    address = row_of("2261 Market Street")
    first_width = re.search(r'width:([\d.]+)%', address)
    return [
        ("integrity holds", r.integrity_ok),
        # Qty sits about 72% of the way across the source page; a leading
        # empty cell is what carries that offset to the destination.
        ("Qty is set at the document's own stop",
         bool(lead) and 60 <= float(lead.group(1)) <= 80),
        ("the address columns share the document's boundary",
         bool(first_width) and 30 <= float(first_width.group(1)) <= 50),
        # A literal tab advances to the destination's default stops, which is
        # the bug this mechanism exists to remove.
        ("no literal tab survives inside a stop row",
         qty != "" and "white-space:pre" not in qty
         and "white-space:pre" not in address),
        ("consecutive stop rows share one table",
         "STE 86466" in table_of("2261 Market Street")),
        ("the plain text still reads across the stops",
         "Date due\tJune 11, 2026" in r.rendered.text),
    ]


ITINERARY = DOWNLOADS / "Itinerary2.pdf"


def _outermost_at(html: str, needle: str, tag: str = "table") -> int | None:
    """Start offset of the outermost <tag> enclosing `needle`, if any."""
    target = html.find(needle)
    if target < 0:
        return None
    stack: list[int] = []
    for m in re.finditer(rf"<{tag}\b|</{tag}>", html):
        if m.start() >= target:
            break
        if m.group().startswith(f"<{tag}"):
            stack.append(m.start())
        elif stack:
            stack.pop()
    return stack[0] if stack else None


def case_drawn_boxes():
    """Drawn enclosures are containers: content stays inside, borders travel.

    Read without the boxes, the itinerary's fare table merged row-wise into
    the GST panel beside it -- "Arrival User Development Fee  ₹708  Private
    Limited" -- and the borders the document draws never arrived at all.
    """
    if not ITINERARY.exists():
        return [("itinerary present", True)]
    r = process(capture_page(ITINERARY, 1))
    html, text = r.rendered.html, r.rendered.text
    lines = text.split("\n")
    order = [
        text.find(n)
        for n in ("AirFare Charge", "Total fare", "GST Details", "Contact Details")
    ]
    return [
        ("integrity holds", r.integrity_ok),
        ("all four boxes arrive with their borders",
         html.count("border:1px solid") == 4),
        # Beside each other: one outer table holds both. In one piece: a box's
        # whole document shares one cell of it -- which the old cross-merged
        # stop rows cannot fake, since they spread the box over many rows.
        ("boxes beside each other stay beside each other",
         _outermost_at(html, "Flight summary") is not None
         and _outermost_at(html, "Flight summary")
         == _outermost_at(html, "GST Details")
         and _outermost_at(html, "Flight summary", "td") is not None
         and _outermost_at(html, "Flight summary", "td")
         == _outermost_at(html, "Total fare", "td")),
        ("content of different boxes never shares a line",
         not any("₹708" in l and "Private" in l for l in lines)
         and not any("Fuel Charge" in l and "mail" in l for l in lines)),
        ("a box reads as its own document, top to bottom",
         all(a < b for a, b in zip(order, order[1:]))),
        ("a fare and its label stay one row", "Fuel Charge\t₹5,600" in text),
        ("the box border survives conflict resolution (separate model)",
         "border-collapse:separate" in html),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


PROGRAMME = DOWNLOADS / "ILTM Asia Pacific 2026 VIP MEDIA PROGRAMME Final  (1).pdf"


def case_merged_row_dividers():
    """A column divider interrupted by merged rows is still one divider.

    Word omits the time/content divider through the full-width day-header
    rows, so it arrives as three collinear segments. Requiring one unbroken
    segment lost the columns, killed the lattice, and rebuilt every wrapped
    line of the dinner cell as a bordered row of its own.
    """
    if not PROGRAMME.exists():
        return [("programme present", True)]
    r = process(capture_page(PROGRAMME, 0))
    html, text = r.rendered.html, r.rendered.text
    return [
        ("integrity holds", r.integrity_ok),
        # An image carries no characters, so carrying it is free fidelity --
        # and the one thing everyone notices missing.
        ("the logo travels with the page",
         html.count("data:image/png;base64,") == 1),
        ("a picture adds nothing to the text", "data:" not in text),
        ("the day's schedule is one table, not fragments", r.tables == 1),
        ("no cell fragment becomes a row of its own",
         not any(l.startswith("\t") for l in text.split("\n"))),
        ("a cell keeps its whole document",
         _outermost_at(html, "immersive evening", "td") is not None
         and _outermost_at(html, "immersive evening", "td")
         == _outermost_at(html, "Transfer pick-up", "td")),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


TRANSCRIPT = DOWNLOADS / "All_transcripts_up_to_2024.pdf"
SIDE_BY_SIDE_GRIDS = DOWNLOADS / "0478_w21_qp_22.pdf"


def case_grid_under_a_rule():
    """A grid drawn inside a wider rule's extent is a grid, not underlines.

    Reported 2026-08-06: a progress report's ten-row subject table pasted as
    ten paragraphs with a horizontal line between each, and its header split
    across a borderless two-cell row. Three separate mechanisms had to hold:

    * The section rule above the table is 45pt wider than the table and was
      met first, so every one of the table's twelve row boundaries was
      discarded as "an underline inside the lattice".
    * Word draws each cell's border separately, and a thin filled rect arrives
      as its two long edges a point apart; merging position and extent in one
      chained pass let the second edge reach back across the break at each
      column divider. On the exam paper below that fused three side-by-side
      tables' row boundaries into one rule spanning all three, and the outer
      two then lost the boundary and merged two of their rows.
    * MuPDF merges characters sharing a baseline and a style into one span
      across the cell edge, so "S.No Subject Name" arrived as one run whose
      midpoint sits in the second column.

    And the corners of the student-details box -- 2pt square fills where its
    borders meet -- were being offered as bullets, so the paste opened with a
    list the document does not have.
    """
    if not TRANSCRIPT.exists():
        return [("transcript present", True)]
    # The drag that was reported: the table and nothing else.
    r = process(capture_between(TRANSCRIPT, 0, "S.No", "10 Computer Science A*"))
    html, text = r.rendered.html, r.rendered.text
    whole = process(capture_page(TRANSCRIPT, 0))
    part = process(
        capture_between(
            TRANSCRIPT, 0, "3 English Literature", "7 International Mathematics A*"
        )
    )
    checks = [
        ("integrity holds", r.integrity_ok),
        ("the subject table is one table", r.tables == 1),
        # Eleven boundaries drawn, eleven rows: the count is the whole point,
        # because losing them to the rule above lost every row at once.
        ("all eleven rows survive", len(rows_of(html)) == 11),
        ("every row is three cells", all(len(c) == 3 for c in rows_of(html))),
        ("a row is three cells, not one paragraph",
         "1\tEnglish Language\tA*" in text and "10\tComputer Science\tA*" in text),
        # The divider is drawn between them; one run is not two cells.
        ("the header splits at the drawn divider",
         "Subject Name" not in re.sub(r"<[^>]+>", "", cell_body(html, "S.No"))),
        ("Subject Name is its own cell",
         _outermost_at(html, "Subject Name", "td")
         != _outermost_at(html, "S.No", "td")),
        # The lattice owns its rules, so none of them can also be a separator.
        ("no row boundary escapes as a divider", "<hr" not in html),
        ("a box corner is not a bullet",
         "<li" not in whole.rendered.html and "•" not in whole.rendered.text),
        ("the whole page keeps the table too", whole.tables == 1),
        # Boundary cover, not lattice cover: a drag of five rows carries no
        # rule wider than itself, so the unruled path recovers the same grid
        # and no mutation of the grouping reddens this. It is here because a
        # whole page cannot fail at a boundary and this can.
        ("a partial drag inside the table is still a table",
         part is not None and part.tables == 1 and len(rows_of(part.rendered.html)) == 5),
        ("the capture stays fast", r.elapsed < 1.0),
    ]
    if not SIDE_BY_SIDE_GRIDS.exists():
        return checks + [("side-by-side grids present", True)]
    g = process(capture_page(SIDE_BY_SIDE_GRIDS, 1))
    gtext = g.rendered.html
    return checks + [
        ("three grids side by side are three tables", g.tables == 3),
        # C4/C5 and F4/F5 are the rows either side of the boundary that the
        # fused rule swallowed. They are separate rows or they are not.
        ("a boundary shared across grids stays each grid's own",
         "C4" in gtext and "C5" in gtext
         and _outermost_at(gtext, "C4", "tr") != _outermost_at(gtext, "C5", "tr")
         and _outermost_at(gtext, "F4", "tr") != _outermost_at(gtext, "F5", "tr")),
        ("integrity holds across the grids", g.integrity_ok),
    ]


ARRIVAL_CARD = DOWNLOADS / "SGArrivalCard_280620261626.pdf"


def case_measured_typography():
    """Spacing and weight are read off the page, not assumed.

    Reported 2026-08-06: an arrival card pasted as one grey slab. Everything
    that makes it readable is typography the code was supplying a constant for
    instead of measuring:

    * The card separates its groups with a blank line -- 19pt where its usual
      gap is 4 -- and every block was emitted with the same fixed margin, so
      all of them vanished at once.
    * Its answers are set in Roboto-Medium against Roboto-Regular labels. No
      descriptor bit is set and the name does not say bold, so every value
      arrived as light as its own label.
    * Line spacing was never stated at all, so a paragraph set open arrives at
      whatever the destination defaults to.
    """
    if not ARRIVAL_CARD.exists():
        return [("arrival card present", False)]
    r = process(capture_page(ARRIVAL_CARD, 1))
    html, text = r.rendered.html, r.rendered.text
    # The card's answers are the traveller's own details, so they are named in
    # the local file, never here.
    card = LOCAL_NAMES.get("arrival_card", {})
    # Either side: the space above a table is carried by the paragraph before
    # it, because a container's own margin does not survive the paste.
    gaps = [float(g) for g in re.findall(r"margin-(?:top|bottom):([\d.]+)pt", html)]

    def bold_body(needle: str) -> bool:
        """Whether the block holding `needle` is emphasised."""
        at = html.find(needle)
        return at > 0 and "<b>" in html[max(0, at - 220):at]

    return [
        ("integrity holds", r.integrity_ok),
        # Four measured breaks in the source: two group gaps, Trip Information,
        # Others. Counted, so "some spacing appeared" cannot pass for it.
        (f"the document's own breaks travel ({len(gaps)} seen)", len(gaps) >= 4),
        ("a break is the gap the document leaves, not a constant",
         any(13.0 <= g <= 21.0 for g in gaps)),
        ("the section break is wider than a group break",
         bool(gaps) and max(gaps) > min(gaps) + 3),
        # Docs pushes a container's margin down onto the paragraph in every one
        # of its cells, so 15pt above a two-row group arrived as 15pt above
        # each row and spread the whole form out.
        ("no measured space is put on a container",
         not re.search(r"<(?:table|ul|ol)[^>]*margin-(?:top|bottom):[\d.]+pt", html)),
        # Emphasis is relative: Medium against Regular is this page's bold.
        ("a value set in the heavier face of its own family is bold",
         bold_body(card.get("name", "?")) and bold_body(card.get("place", "?"))),
        ("its label, set in the family's text weight, is not",
         not bold_body("Full Name (In Passport)")),
        ("nothing is invented: the card is not a table", r.tables == 0),
        ("every field still arrives", card.get("email", "?") in text
         and card.get("hotel", "?") in text),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


PROGRAMME = DOWNLOADS / "ILTM Asia Pacific 2026 VIP MEDIA PROGRAMME Final  (1).pdf"


def case_line_breaks():
    """Where a line ends, and whether the producer's word for it is worth having.

    Reported 2026-08-07 against the ILTM programme, three symptoms of two
    mistakes about the same thing -- where a line of the page stops.

    * "tranquil Japanese garden" arrived raised half a line above the sentence
      it finishes, and so did two other whole body lines. MuPDF had flagged
      them superscript: it decides the flag by comparing a span's origin
      against the baseline of the line it put the span in, and each of these
      lines has an empty paragraph's 5pt space grouped into it, sitting on its
      own baseline. Whichever glyph MuPDF meets first defines the baseline, so
      the body text is the thing reported as displaced.
    * "...followed by welcome drinks and a" and "seated dinner from 20:00..."
      arrived as two paragraphs with a blank line between them. The first ends
      0.44pt short of a slack worth 5.5% of the column, so it was read as a
      line its author ended -- while the word it could not fit, "seated", is
      24pt wide against the 22.8pt it had left.
    * "Small Luxury Hotels of the World" and "Meliá Hotels International" are
      two press conferences at two times and arrived as one line. Measured
      against the longest line *in its own cell*, the longest line is flush
      with the margin by construction and always reads as wrapped. A table
      column wraps every cell in it at one edge; a cell cannot know where.
    """
    if not PROGRAMME.exists():
        return [("ILTM programme present", False)]
    r = process(capture_page(PROGRAMME, 0))
    html, text = r.rendered.html, r.rendered.text

    def between(first: str, second: str) -> str:
        """The markup separating two pieces of text, or a sentinel if unpaired."""
        at = html.find(first)
        to = html.find(second, at) if at >= 0 else -1
        return html[at:to] if at >= 0 and to >= 0 else "\0"

    def one_block(first: str, second: str) -> bool:
        """Whether two consecutive lines arrive inside a single paragraph."""
        gap = between(first, second)
        return gap != "\0" and "<p" not in gap

    return [
        ("integrity holds", r.integrity_ok),
        # The producer's flag is believed only of a run set smaller than its own
        # line's dominant size. All three of these are 9.1pt on a 9.1pt line.
        ("no body line is raised off its own baseline",
         "vertical-align:super" not in html),
        # Both halves, because the merge was never broken here and would pass on
        # its own: the reported symptom was the raising, in a paragraph the code
        # had already joined correctly.
        ("the sentence it finishes stays with it, and level with it",
         one_block("restaurant set within a", "tranquil Japanese garden")
         and "vertical-align" not in between(
             "restaurant set within a", "tranquil Japanese garden")),
        ("a line broken because the next word did not fit is not a paragraph",
         one_block("welcome drinks and a", "seated dinner from 20:00")),
        # The other direction. Six entries, six times; fusing two of them makes
        # one brand out of two and leaves a time with nothing beside it. Asserted
        # on the markup, not the plain form -- a cell joins its paragraphs with a
        # space there, so the two readings look identical in plain text.
        ("entries listed one per line are not fused",
         not one_block("Small Luxury Hotels of the World",
                       "Meliá Hotels International")),
        ("every press conference still arrives",
         text.count("Meliá Hotels International") == 1
         and "Abercrombie & Kent / Crystal Cruises" in text),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


def case_full_width_row():
    """A row the grid draws no divider through is one cell, and columns have widths.

    Reported 2026-08-07 on the same page. "MONDAY, 29 JUNE" arrived inside a box
    the programme does not draw: the grid's own divider stops above that row and
    resumes below it -- which is how a section header spanning the whole width is
    drawn -- and it was emitted as the heading plus an empty cell beside it, both
    ruled. `_divider_coverage` already forgives those gaps so the divider still
    counts as one column; nothing read them for what they say about the row.

    Removing the empty cell then cost the times column its width, because the
    heading was the only thing holding it open and a destination sizes a column
    from the text in it. The page states the width -- it drew the divider at
    110.9 of 33.2..529.0 -- so it is measured rather than left to the paste, and
    with it "18.00 - 19.00" stays on the one line the document set it on.
    """
    if not PROGRAMME.exists():
        return [("ILTM programme present", False)]
    r = process(capture_page(PROGRAMME, 0))
    html = r.rendered.html
    def row_of(needle: str) -> str:
        at = html.find(needle)
        if at < 0:
            return ""
        return html[html.rfind("<tr>", 0, at):html.find("</tr>", at)]

    days = ["MONDAY, 29 JUNE", "TUESDAY, 30 JUNE", "WEDNESDAY, 1 JULY"]
    heading = html.find(days[0])
    row = row_of(days[0])
    return [
        ("integrity holds", r.integrity_ok),
        ("the day heading is one cell across the grid",
         heading > 0 and 'colspan="2"' in row),
        # All three of them: MONDAY, TUESDAY and WEDNESDAY are drawn alike, and
        # one spanning row would pass a test that only asked whether any did.
        ("every day heading, not just the first",
         html.count('colspan="2"') == 3),
        # The visible symptom, stated the way the reader met it: a bordered box
        # beside the heading, holding nothing.
        ("no empty cell is drawn beside one",
         all(row_of(d).count("<td") == 1 for d in days)),
        # The narrow column is the one that loses when a destination sizes from
        # content, and it is the one the reader pairs every row by.
        ("the drawn column widths travel",
         len(re.findall(r'<td width="(\d+)%"', html)) >= 20),
        ("the times column is given the share the page drew",
         any(12 <= int(w) <= 20 for w in re.findall(r'<td width="(\d+)%"', html))),
        # Even at the right share, the destination is narrower than the page and
        # the type does not shrink with it, so "10.00 - 10.20" broke over two
        # lines while the brand beside it stayed on one -- six times no longer
        # standing beside six press conferences.
        ("a column the document never wrapped does not wrap here",
         all("white-space:nowrap" in row_of(t)
             for t in ("10.00 – 10.20", "18.00 – 19.00"))),
        # Only because there is running text beside it to give way instead. The
        # prose column wraps in the document and must keep wrapping.
        ("the prose beside it still wraps",
         "white-space:nowrap" not in
         row_of("Explora Journeys").split("</td>")[1]),
    ]


REMITTANCE = DOWNLOADS / "62339480208136532863.pdf"


def case_unreported_neighbours():
    """An inexact match must not sweep in the column beside the selection.

    Reported 2026-08-07. A drag over the remittance stub's amounts panel came
    back with "Customer Name: ABSECON CITY PUBLIC SCHOOL DISTRICT" and "and PO
    Number: 26-00025" wedged into the middle of it -- two lines from the block
    on the *other side* of the page, which the drag never touched.

    The stub is two columns, so the file reads straight across both and the
    exact rungs cannot match Preview's column-only report. The approximate rung
    then answers with a contiguous *range*, and everything the page stores
    between the first and last selected character comes along. It took 287
    characters where Preview reported 223, and 287 - 223 = 64 is exactly the
    folded length of those two lines.

    It was also the cause of the second symptom: with a left column present the
    grid reserved 64% of the width for it, the amounts column fell to 18%, and
    "$ ________________________" no longer fitted on one line.
    """
    if not REMITTANCE.exists():
        return [("remittance stub present", False)]
    # The right-hand panel alone, in Preview's own reading order -- which is not
    # an order the file uses, so no exact rung can match it.
    selection = "\n".join([
        "Customer Number :\t423667\tUSD",
        "Invoice Number :\t208136532863",
        "Invoice Date :\t03-NOV-2025",
        "Due Date :\t03-DEC-2025",
        "Taxes :\t$\t0.00",
        "Shipping/Handling :\t$\t0.00",
        "Invoice Amount :\t$\t65.52",
        "      Less payments :\t$\t0.00",
        "      Balance DUE:\t$\t65.52",
        "Remittance Amount :\t$ ________________________",
    ])
    r = process(Capture(
        text=selection, document=REMITTANCE, app_name="Preview",
        layers=["document", "accessibility"],
    ))
    html, text = r.rendered.html, r.rendered.text
    # The cell that actually holds the rule, not every width on its row: with
    # the bug in place that row also carries a 64% empty spacer for the column
    # the drag never touched, and taking the widest passed against it.
    amount = cell_holding(html, "________") or ""
    width = re.search(r"width:([\d.]+)%", amount)
    return [
        ("integrity holds", r.integrity_ok),
        # Named, not counted: a length check passes on the wrong two lines.
        ("the block the drag never touched does not travel",
         "ABSECON" not in text and "PO Number" not in text),
        ("everything the drag did touch still does",
         all(t in text for t in ("423667", "208136532863", "03-DEC-2025",
                                 "Balance DUE", "65.52"))),
        # The file and the application now agree, so there is nothing left to
        # warn about. This warning naming a difference *is* the symptom.
        ("no boundary difference is left to report",
         not any("boundaries differ" in w for w in r.warnings)),
        # The rule's own cell had 18.3% before, and below about 30% it wraps.
        ("the amounts keep a column they fit in",
         bool(width) and float(width.group(1)) >= 35.0),
        ("the entry at the right stop is held to one line",
         "white-space:nowrap" in amount),
        ("the capture stays fast", r.elapsed < 1.0),
    ]


def case_stop_rows_do_not_wrap():
    """A piece set at a right-hand stop was one line, and stays one line.

    Reported 2026-08-07. Every date on the résumé arrived broken over two lines
    -- "Houston, / TX", "May 2026 – / Present" -- and the extra lines were also
    the whole of the "spacing is not the same as the source" complaint.

    The columns are percentages of whatever width the destination gives the
    table, but the type does not shrink with them: a page set 612pt wide,
    pasted into a body two thirds of that, has every column a third too narrow
    at full type size. Under `table-layout:fixed` that width is a ceiling, so
    the line broke. The document's own priority is the opposite -- it put the
    entry on one line and let the running text beside it wrap.
    """
    path = newest_resume("Rice University")
    if path is None:
        return [("resume present", False)]
    r = process(capture_page(path, 0))
    html = r.rendered.html

    # `cell_holding` looks inside table cells only: "Houston, TX" also appears
    # in the contact line at the top of the page, and a plain `find` matched
    # that one instead, so the check passed against the broken code.
    entry = cell_holding(html, "Houston, TX") or ""
    beside = cell_holding(html, "Rice University") or ""
    width = re.search(r"width:([\d.]+)%", entry)

    # One right-hand stop, used once per entry. The résumé's dates all end at
    # 578.9 and begin at seven different places, purely because they are seven
    # different lengths -- so reading each piece's *left* edge as its stop
    # invented seven columns for one. A browser hid it, since right alignment
    # inside a full-width table lands on the margin whatever the column is;
    # Google Docs places the text by the column it was handed, and did not.
    grids = [
        tuple(re.findall(r"width:([\d.]+)%", table)[1:])
        for table in re.findall(r"<table[^>]*>.*?</table>", html, re.S)
    ]
    grids = [g for g in grids if g]
    # The last cell of every stop row: `_edge_padding` gives it, and only it,
    # `padding-right:0`.
    last_cells = [
        c for c in re.findall(r"<td[^>]*>", html) if "padding-right:0" in c
    ]
    return [
        ("integrity holds", r.integrity_ok),
        ("the right-set entry is found in a cell of its own", bool(entry)),
        ("it is held to one line", "white-space:nowrap" in entry),
        ("it is still set against the right margin",
         "text-align:right" in entry),
        # The running text beside it is what absorbs a narrower destination.
        ("the text it sits beside is still free to wrap",
         bool(beside) and "white-space:nowrap" not in beside),
        # Under a fixed layout the declared width is a ceiling and no amount of
        # nowrap can win it back, so the table has to be able to give.
        ("the stop gives way before the line does",
         "table-layout:fixed" not in html),
        # And the stop still has to be the document's. An equal split would put
        # this column near 50%; the résumé sets it about a tenth of the way in.
        ("the width is still the document's own stop, not a share",
         bool(width) and float(width.group(1)) < 25.0),
        # Six entries under six headings, so six tables. They are one stop.
        (f"every stop table declares the same columns ({len(grids)} of them)",
         len(grids) >= 5 and len({tuple(sorted(set(g))) for g in grids}) == 1),
        # A stop is where content *opens*. Snapping a piece to the nearest
        # boundary let one land on the right margin itself, which gave it a
        # column of zero width and its whole row to the text beside it.
        ("no entry is given a column of no width",
         all(float(w) > 1.0 for g in grids for w in g)),
        # And *every* entry against the margin is right-set, including the
        # widest, which opens the shared column and so also starts at its
        # stop. Read per cell it looked left-set; the HTML draws either the
        # same, but Docs' own form makes a real tab stop of the alignment,
        # and a left stop at 73% of a 468pt body broke "May 2029 (Expected
        # Graduation)" over two lines (reported 2026-08-16). The column knows
        # what the cell cannot: every other row is right-set to it.
        (f"every entry on the margin is right-set "
         f"({sum('text-align:right' in c for c in last_cells)} of {len(last_cells)})",
         len(last_cells) >= 5
         and all("text-align:right" in c for c in last_cells)),
        ("the capture stays fast", r.elapsed < 1.0),
    ] + _stop_row_edges(html)


def case_hanging_indent_wrap():
    """A wrapped line of a list item belongs to that item, not beside it.

    Reported 2026-08-07 against the constitution's `8.a.iv`: "Market and sell to
    the general Rice public, setting up time and location" and "for merchandise
    distribution." are one sentence, one item, and both begin at x=180 -- and
    the second arrived as a paragraph of its own, a blank line under its own
    first half and at a different indent.

    The item's marker hangs to the left of its text -- "iv." at 150.85, the text
    at 180.00 -- and the continuation was being measured against the block's
    leftmost edge, which is the marker's. 29.15pt against a tolerance of 28.5:
    over by the width of the marker. Wrapped lines of a hanging indent align
    under the *text*, which is what a hanging indent is.

    Built rather than shipped, so the one measurement it turns on -- a marker
    set apart from the text it introduces, and a wrap under that text -- is
    stated here instead of hidden in a binary. `test_cases/*.pdf` is gitignored,
    so the real page cannot be a case even though it is the reported one.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page()
    for x, y, text in [
        (90, 100, "5. Duties of the Treasurer"),
        (126, 118, "a. Manage club finances and do proper analyses to determine the"),
        (144, 136, "spending habits for events;"),
        (126, 154, "b. Establish a system for accounting for all expenses and receipts;"),
        # The marker and its text are separate pieces of one visual line...
        (150, 172, "iv."),
        (180, 172, "Market and sell to the general Rice public, setting up a time and"),
        # ...and the item wraps under the text, 30pt right of the marker.
        (180, 190, "location for merchandise distribution."),
        (90, 208, "6. Duties of the Freshman Representative"),
    ]:
        page.insert_text((x, y), text, fontname="helv", fontsize=11)
    path = Path(tempfile.mkdtemp()) / "hanging.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 0))
    html, plain = r.rendered.html, r.rendered.text
    item = next(
        (m.group(1) for m in re.finditer(r"<li[^>]*>(.*?)</li>", html, re.S)
         if "Market and sell" in re.sub(r"<[^>]+>", "", m.group(1))),
        "",
    )
    return [
        ("integrity holds", r.integrity_ok),
        ("the item is emitted as a list item", bool(item)),
        # The whole of the claim: one sentence, one item. Naming neither the
        # rule nor the markup that satisfies it -- an emitter that kept them
        # together some other way passes, and the shipped one before today's
        # fix does not.
        ("the wrapped half stays inside its own item",
         "for merchandise distribution." in re.sub(r"<[^>]+>", "", item)),
        # ...and is not left standing outside as a block of its own, which is
        # the shape the user saw: a blank line, then a differently-indented
        # orphan. Checked in the plain form too, since that is what a chat
        # client is handed.
        ("no orphan paragraph is left beside it",
         not re.search(r"<p[^>]*>\s*location for merchandise", html)),
        # In the plain form too, which is all a chat client is handed. Squeezing
        # the whitespace first would make this vacuous -- the blank line is the
        # entire defect, and normalising it away passes against the broken code.
        ("the sentence is unbroken in the plain form",
         "time and location for merchandise distribution." in plain),
        # The guard in the other direction: the wrap must not become a level of
        # its own, and the outline around it must survive unchanged.
        ("the wrap is not read as a deeper level", _list_depth(html)[1] <= 3),
        ("the items around it are untouched",
         "Establish a system for accounting" in plain
         and "Duties of the Freshman Representative" in plain),
    ]


def _stop_row_edges(html: str) -> list[tuple[str, bool]]:
    """Where a stop row claims a position, and where it declines to.

    Reported 2026-08-07: in Google Docs every date sat about two characters
    left of the bullets beside it while the left column stayed flush. Measured
    there the same day, on a 468pt body: a stop table whose cells all said
    `padding:0` arrived **456.75pt** wide, and the right-hand stop *is* the
    table's right edge, so the whole 11.25pt came off the date. The same table
    with zero stated only on the row's two outer edges arrives 466.8pt.

    Google Docs charges a pasted table for the padding it is told to drop, and
    honours the zero when it draws -- so the cost is invisible in a browser,
    where all three spellings are pixel-identical. That is why this is asserted
    on the markup: the only renderer that can tell them apart cannot be driven
    from here. The claim is still a claim about position and not about a
    mechanism -- an emitter that reached the margin some other way would state
    these edges too, and one that says `padding:0` everywhere cannot.
    """
    rows = [
        re.findall(r"<td([^>]*)>", row)
        for table in re.findall(r"<table[^>]*>.*?</table>", html, re.S)
        for row in re.findall(r"<tr>(.*?)</tr>", table, re.S)
    ]
    rows = [cells for cells in rows if len(cells) > 1]
    if not rows:
        return [("stop rows are emitted at all", False)]
    def zeroed(cell: str, side: str) -> bool:
        """Whether this cell is stated to have no padding on that side.

        The shorthand counts: `padding:0` is a zero on all four, and asserting
        against the long form alone would pass on the very markup this exists
        to keep out.
        """
        return bool(
            re.search(rf"padding-{side}:\s*0", cell)
            or re.search(r"padding:\s*0(?![.\d])", cell)
        )

    inner = [  # every edge that faces another column rather than the margin
        (cell, side)
        for cells in rows
        for i, cell in enumerate(cells)
        for side in (
            (["right"] if i < len(cells) - 1 else [])
            + (["left"] if i > 0 else [])
        )
    ]
    return [
        (f"every row opens flush with the margin ({len(rows)} rows)",
         all(zeroed(cells[0], "left") for cells in rows)),
        ("every right-hand stop is flush with the margin",
         all(zeroed(cells[-1], "right") for cells in rows)),
        # And nowhere else. A zero stated on an edge between two columns claims
        # a position no measurement was made of, and Google Docs charges the
        # table for it: 11.25pt of a 468pt body, taken off the right-hand stop.
        (f"no zero is claimed between two columns ({len(inner)} such edges)",
         not any(zeroed(cell, side) for cell, side in inner)),
        # ...while the vertical zeros stay, or Docs' own 5pt spreads every entry
        # away from its own bullets (mistake 8, in the other direction).
        ("the rows are not spread apart",
         all(zeroed(cell, "top") and zeroed(cell, "bottom")
             for cells in rows for cell in cells)),
    ]


def _drag_capture(path: Path, pageno: int, start, end, reported: str,
                  scale: float = 1.5, origin=(400.0, 60.0)):
    """A capture made with the mouse, from two points in the page's own space.

    The daemon sees a drag in screen points and the page's rectangle on screen;
    both are manufactured here from a chosen zoom and window position, so the
    whole mapping is exercised — screen point, frame, page, caret — with only
    the accessibility read itself standing in. That read cannot be driven from
    a test: it needs Preview open and a human hand on the trackpad.
    """
    import fitz
    from switch.geometry import Drag

    doc = fitz.open(str(path))  # held: a Page whose document is collected dies
    rect = doc[pageno].rect
    ox, oy = origin
    frames = {}
    for n in range(pageno + 1):
        frames[n] = (ox, oy + n * rect.height * scale,
                     rect.width * scale, rect.height * scale)

    def screen(point):
        return (ox + point[0] * scale,
                oy + pageno * rect.height * scale + point[1] * scale)

    return Capture(
        text=reported, document=path, app_name="Preview",
        layers=["document", "accessibility"],
        drag=Drag(start=screen(start), end=screen(end),
                  at=time.monotonic(), frames=frames),
    )


def case_drag_geometry():
    """The selection is measured, not searched for.

    The historical design error is asking Preview *what* was selected. It
    answers with a string in its own reading order, missing the glyphs it could
    not order, and everything downstream exists to find that string back in the
    file. A drag is two points, and a page's rectangle on screen is one
    attribute read, so the region can be measured instead — after which nothing
    is compared at all and no rung of the matching ladder is reached.

    Checked here against the two ways it can go wrong rather than only the way
    it should work: a drag confined to one column must not drag the other one
    in, and a drag down the middle of a paragraph must not clip the lines it
    crosses to its own width — a selection is caret to caret in reading order,
    never a rectangle.
    """
    if not REMITTANCE.exists():
        return [("remittance stub present", False)]
    checks = []

    # The amounts panel, dragged on its own. The payee block sits at the same
    # heights on the far side of the page and must not travel.
    cap = _drag_capture(
        REMITTANCE, 0, (375, 572), (560, 682),
        reported="Customer Number : 423667 USD Invoice Number : 208136532863",
    )
    r = process(cap)
    text = r.rendered.text
    # A drag that ends past the foot of the page takes everything above it --
    # including whatever reading order put last, which is not always the piece
    # sitting lowest. The arrival card's final row is a question with a short
    # answer out to the right whose box ends 0.9pt higher, so the closing caret
    # landed on the question's end at offset 903 of 905 and the answer never
    # travelled. A whole-page capture keeps it, which is why only a drag can
    # see this.
    import glob as _glob

    cards = sorted(_glob.glob(str(DOWNLOADS / "SGArrivalCard_*.pdf")))
    if cards:
        card = Path(cards[-1])
        import fitz as _fitz

        _doc = _fitz.open(str(card))
        _w, _h = _doc[1].rect.width, _doc[1].rect.height
        tail = process(_drag_capture(card, 1, (10, 10), (_w - 10, _h - 10),
                                     reported="Personal Information"))
        checks.append(("a drag past the foot of the page takes the last answer",
                       tail.rendered.text.rstrip().endswith("NO")))
        checks.append(("and it still holds together", tail.integrity_ok))

    checks += [
        ("the drag locates the selection with no matching at all",
         "drag-geometry" in r.layers),
        ("no rung of the text ladder is reached",
         not any(x in r.layers for x in
                 ("approximate-span", "content-recovery"))),
        # Preview reported two lines; the drag covered eleven. The file is the
        # authority, so all eleven arrive.
        ("everything under the pointer arrives, not only what Preview named",
         all(t in text for t in ("03-DEC-2025", "Balance DUE", "Remittance"))),
        ("the column the pointer never entered stays behind",
         "ABSECON" not in text and "PO Number" not in text),
        ("integrity holds", r.integrity_ok),
        ("the capture stays fast", r.elapsed < 1.0),
    ]

    # A drag down the middle of a block of prose. Its two ends are mid-line, so
    # the lines between them must arrive whole — the danger of having geometry
    # is treating the selection as the box the pointer swept.
    path = newest_resume("Rice University")
    if path is None:
        return checks + [("resume present", False)]
    doc = fitz.open(str(path))
    # A genuinely wrapped paragraph: three lines or more, and wide. "Taller
    # than one line" is not that — it matched the name at the top of the page,
    # a single 24pt line, and the check then proved nothing.
    body = [
        b for b in doc[0].get_text("blocks")
        if b[4].strip().count("\n") >= 2 and b[2] - b[0] > 300
    ][:1]
    if not body:
        return checks + [("a wrapped paragraph exists", False)]
    x0, y0, x1, y1, content = body[0][:5]
    mid = (x0 + x1) / 2.0
    # From just before the block's first character to half way along its last
    # line. The drag's own horizontal band is therefore narrower than the lines
    # it crosses, which is the whole point of the check below — and everything
    # `reported` names is genuinely inside it, so the staleness guard has no
    # reason to fire.
    r2 = process(_drag_capture(
        path, 0, (x0 - 2, y0 + 3), (mid, y1 - 3),
        reported=content.strip()[:120]))
    got = r2.rendered.text
    # The interior line of the block, whole. Taken from the source itself so
    # this cannot pass by matching something the test made up.
    interior = [ln for ln in content.strip().splitlines()[1:-1] if len(ln) > 25]
    checks += [
        ("a drag through prose also goes by geometry",
         "drag-geometry" in r2.layers),
        ("the lines it crosses arrive whole, not clipped to its width",
         bool(interior) and all(
             ln.strip()[:40] in got.replace("\n", " ") for ln in interior[:2])),
        ("integrity holds for a partial drag", r2.integrity_ok),
    ]

    # A drag the user made a minute ago somewhere else must not be believed.
    stale = _drag_capture(
        REMITTANCE, 0, (20, 680), (300, 715),
        reported="Customer Number : 423667 USD Invoice Number : 208136532863",
    )
    r3 = process(stale)
    checks.append((
        "a drag that names a region the application never saw is rejected",
        "drag-geometry" not in r3.layers,
    ))
    return checks


def case_cell_typography():
    """Inside a table cell: a name is not a list, and centred text is centred.

    Both reported 2026-08-08 against `Grade - 12 - 1st Semester Syllabus`.

    "B. M. (HL)" is a subject's name and by its text alone cannot be told from
    item B of a list. Emitted as one, the "B." left the text -- the list draws
    its own marker -- and Google Docs added its own list indent, so two rows of
    the timetable sat shifted right of every other row reading "M. (HL)".

    The durations in that table are centred in their column: 253.2, 253.2 and
    253.2, starting at 227.1, 236.9 and 243.3. A cell is passed no right edge,
    since the destination decides how wide it is, so alignment was never
    recovered there and each line arrived as a left indent instead -- 23pt of
    one inside a column Docs gives 37pt, which left 14pt for "1 hr" and broke it
    over two lines. The indent was not misplacing the text; it was wrapping it.

    Lines set centred share a midpoint whatever the cell measures around them,
    which is a thing that can be read off the lines alone.
    """
    import tempfile

    doc = fitz.open()
    page = doc.new_page(width=612, height=300)
    size = 10.0
    cols = [40, 160, 280, 420]
    rows_y = [40, 130, 220]
    for x in cols:
        page.draw_line((x, rows_y[0]), (x, rows_y[-1]), width=0.6)
    for y in rows_y:
        page.draw_line((cols[0], y), (cols[-1], y), width=0.6)

    def centred(x0, x1, y, text):
        width = fitz.get_text_length(text, "helv", size)
        page.insert_text(((x0 + x1 - width) / 2.0, y), text,
                         fontname="helv", fontsize=size)

    # Left cell of each row: a name that reads exactly like a list marker.
    page.insert_text((50, 70), "B. M. (HL)", fontname="helv", fontsize=size)
    page.insert_text((50, 160), "B. M. (SL)", fontname="helv", fontsize=size)
    # Middle cell: three durations, each centred in its own column.
    for i, (y, text) in enumerate(
        ((60, "1 hr 15 min"), (85, "45 min"), (110, "1 hr"))
    ):
        centred(cols[1], cols[2], y, text)
    for y, text in ((150, "1 hr 30 min"), (175, "45 min"), (200, "2 hr")):
        centred(cols[1], cols[2], y, text)
    for y, text in ((70, "Chapter 1-34"), (160, "Chapter 1-10")):
        page.insert_text((cols[2] + 10, y), text, fontname="helv", fontsize=size)
    path = Path(tempfile.mkdtemp()) / "cell_typography.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 0))
    html, plain = r.rendered.html, r.rendered.text
    flat = re.sub(r"<[^>]+>", "", html)
    name_cell = cell_body(html, "M. (HL)")
    timing_cell = cell_body(html, "45 min")
    return [
        ("integrity holds", r.integrity_ok),
        ("a table is recognised", "<table" in html),
        # The name keeps its own first letter, in both forms.
        ("the name is not read as a list item", "<ol" not in name_cell),
        ("the name keeps its B.", "B. M. (HL)" in flat and "B. M. (HL)" in plain),
        # The durations are centred, not pushed right by three different indents.
        ("the centred column is centred", "text-align:center" in timing_cell),
        ("...and carries no left indent", "margin-left" not in timing_cell),
        # A cell whose lines share a left edge says nothing about centring and
        # must not be guessed at.
        ("a flush-left cell is left alone",
         "text-align:center" not in cell_holding(html, "Chapter 1-34")),
    ]


def case_small_capitals_label():
    """A label in small capitals is not a script, however small it measures.

    Reported 2026-08-07 against the STAT 310 syllabus. Its top block sets two
    independent columns of entries side by side, and the paste read

        CLASS MEETING TIME:\texam days or university holidays:

    where the right-hand half is a wrapped continuation of OFFICE HOURS, in the
    *other* column. The paste says the class meets on exam days, which the page
    does not.

    Rows band on where a line's box starts, and these two start 5.52pt apart
    against a tolerance of 5.45 -- so the ordinary test correctly refuses them,
    by 0.07pt. What fused them is `_rides_in_band`, the rescue written for the
    formula sheet's subscripts, which admits a *smaller* line into the row
    above. "CLASS MEETING TIME:" is set in small capitals, so its dominant size
    is the small-cap 8.7 against 10.9 body text, and it reads as smaller while
    its own capitals stand at full height.

    Built rather than shipped, so the two measurements it turns on -- a label
    whose dominant size is below body while it holds a body-size character, and
    a neighbour it overlaps but hangs below -- are stated here rather than
    hidden in a binary. The real page is in ~/Downloads and is not in the repo.
    """
    import tempfile

    body, small = 10.91, 8.73

    def small_caps(page, x, baseline, text):
        """Each word's initial at body size, the rest one size down."""
        initial = True
        for ch in text:
            size = body if (initial or not ch.isalpha()) else small
            page.insert_text((x, baseline), ch, fontname="helv", fontsize=size)
            x += fitz.get_text_length(ch, "helv", size)
            initial = not ch.isalpha()

    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    # Left column: an entry every 20.7pt, each labelled in small capitals.
    for baseline, label, value, vx in (
        (252.0, "INSTRUCTOR: ", "Jane Harper", 150.0),
        (272.7, "EMAIL: ", "jmh3@univ.edu", 115.0),
        (293.4, "OFFICE: ", "Maxfield (MXF) 224", 120.0),
    ):
        small_caps(page, 72.27, baseline, label)
        page.insert_text((vx, baseline), value, fontname="helv", fontsize=body)
    # The label that must stay in its own column...
    small_caps(page, 72.27, 314.1, "CLASS MEETING TIME:")
    page.insert_text((99.27, 327.6), "Mon & Wed 2:00-3:15 pm",
                     fontname="helv", fontsize=body)
    # ...and the right column, whose entry wraps onto a line that lands 5.5pt
    # above it -- just outside the row tolerance, so only the script rescue can
    # reach across and fuse the two columns together.
    small_caps(page, 297.62, 294.2, "OFFICE HOURS:")
    page.insert_text((387.38, 294.2), "Starting Week 2; not held on",
                     fontname="helv", fontsize=body)
    page.insert_text((324.62, 308.6), "exam days or university holidays:",
                     fontname="helv", fontsize=body)
    path = Path(tempfile.mkdtemp()) / "small_capitals.pdf"
    doc.save(str(path))

    r = process(capture_page(path, 0))
    plain, html = r.rendered.text, r.rendered.html
    # Tags are stripped to nothing, not to a space: a small-capitals label is
    # emitted one span per size, so "C" and "LASS MEETING TIME" are separated by
    # markup and a space-substituting strip leaves "C LASS M EETING T IME" --
    # which no assertion about the label can ever match, passing whatever the
    # code does.
    flat = re.sub(r"<[^>]+>", "", html)
    fused = [
        line for line in plain.split("\n")
        if "CLASS MEETING TIME" in line and "exam days" in line
    ]
    return [
        ("integrity holds", r.integrity_ok),
        # The whole of the claim, and the sentence the user would read. Named
        # in neither the rule nor the emitted form, so an emitter that keeps
        # them apart some other way passes -- and the shipped one before this
        # fix does not.
        ("the label does not swallow the other column's line", not fused),
        ("...in the rendered form too",
         not re.search(r"CLASS MEETING TIME:\s*exam days", flat)),
        # Both halves still travel: this must not be fixed by dropping one.
        ("the label survives", "CLASS MEETING TIME" in plain),
        ("the wrapped line survives", "exam days or university holidays" in plain),
        # And the rescue itself still works where it was meant to: the small
        # line of a genuine script is still pulled into the row it rides on.
        ("a real script still rides on its line",
         "Mon & Wed 2:00-3:15 pm" in plain),
    ]


def case_typewritten_lines():
    """A column of amounts set in a typewriter face is placed, not wrapped.

    Reported 2026-08-15 against an I-20 pasted into Google Docs: four amounts
    arrived as "$ 67,497 $ 24,065 $" on one line. Nothing about the column is
    drawn -- it is held apart by white space -- so its right edge is wherever
    its own text stops, and "$     67,497" and "$     24,065" are the same six
    digits in Courier and stop on exactly the same point. Each therefore looked
    like a line the page had run out of room on and swallowed the one below it.

    No margin can see this, which is why moving the measurement onto the column
    (2026-08-10) did not help: the column *is* flush, because every entry in it
    was set flush. What separates the case is the face. A face where every
    character is one width aligns by padding with spaces, so where a line stops
    is a fact about its text and not about the column -- the same reasoning the
    message profile already applies to a fixed-width block.

    Built rather than shipped: the two amounts are chosen to be the same number
    of characters, which is the whole of the geometry the case turns on. The
    control beside it is the same shape set in a proportional face, where two
    lines tying at the margin really is a wrapped paragraph.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_typewritten.pdf"
    doc = fitz.open()
    # Each on its own page: the margin is measured over everything the block
    # holds, so a wider line anywhere would move it off the amounts and the
    # case would stop reproducing at all.
    amounts_page = doc.new_page(width=340, height=200)
    for i, amount in enumerate(["$     67,497", "$     24,065", "$", "$"]):
        amounts_page.insert_text((40, 50 + i * 11), amount, fontname="cour",
                                 fontsize=8)
    control = doc.new_page(width=340, height=200)
    for i, line in enumerate(["the quick brown fox jumps over", "the lazy dog"]):
        control.insert_text((40, 50 + i * 11), line, fontname="helv", fontsize=8)
    doc.save(str(path))

    result = process(capture_page(path, 0))
    text = result.rendered.text
    control_text = process(capture_page(path, 1)).rendered.text
    path.unlink(missing_ok=True)
    amounts = [l for l in text.splitlines() if "$" in l]
    return [
        ("integrity holds", result.integrity_ok),
        # Before 2026-08-15 the first two swallowed what followed them and this
        # was a single line reading "$     67,497 $     24,065 $".
        ("each amount keeps its own line", len(amounts) == 4),
        ("and none of them is fused", all(l.count("$") == 1 for l in amounts)),
        # The control: a proportional face is flowed, so two lines tying at the
        # margin are still one paragraph.
        ("a proportional paragraph still joins up",
         "quick brown fox jumps over the lazy dog" in control_text),
    ]


def case_centred_column():
    """A column is centred, and most of its cells cannot tell on their own.

    Reported 2026-08-15 against the STAT 310 syllabus schedule pasted into
    Google Docs: half its Text Reference column arrived centred and half flush
    left, in one table. The page centres every one of that column's 23 lines on
    482.81 -- but alignment was asked of each cell separately, and a cell can
    only answer when it holds two lines that share a midpoint while disagreeing
    about their left edge. Most of those cells hold one line, and where they
    hold two the two are often the same width, so the left edges agree and the
    evidence cancels. Six of twelve could answer; six could not.

    The column knows what no cell in it can, which is the argument
    `column_right` already makes about where a line was wrapped.

    Built rather than shipped, so the geometry it turns on is stated here: the
    right column's entries are centred on one midpoint and are deliberately
    single-line, which is the case no cell can decide. The left column is set
    flush left in the same table and must stay there -- the rule has to be
    evidence a column supplies, not a default it applies.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_centred_column.pdf"
    doc = fitz.open()
    page = doc.new_page(width=420, height=220)
    cols = [40, 260, 380]
    rows = [40, 66, 92, 118, 144]
    for x in cols:
        page.draw_line((x, rows[0]), (x, rows[-1]), width=0.6)
    for y in rows:
        page.draw_line((cols[0], y), (cols[-1], y), width=0.6)
    entries = [
        ("Course intro; sets", "1.1"),
        ("Total prob; Bayes rule", "1.4, 1.5"),
        ("PMF; special distributions", "2.1, 2.2"),
        ("Moment generating functions", "4.1"),
    ]
    mid = (cols[1] + cols[2]) / 2.0
    for r, (lesson, reference) in enumerate(entries):
        y = rows[r] + 17
        page.insert_text((cols[0] + 4, y), lesson, fontsize=9)
        # Centred on one midpoint, one line per cell: the case a cell cannot
        # answer, because there is no second line to share a centre with.
        width = fitz.get_text_length(reference, fontsize=9)
        page.insert_text((mid - width / 2.0, y), reference, fontsize=9)
    doc.save(str(path))

    result = process(capture_page(path, 0))
    html = result.rendered.html
    centred = [
        "text-align:center" in cell_body(html, reference)
        for _, reference in entries
    ]
    flush = [
        "text-align:center" in cell_body(html, lesson) for lesson, _ in entries
    ]
    path.unlink(missing_ok=True)
    return [
        ("integrity holds", result.integrity_ok),
        ("the drawn grid is read as a table", result.tables == 1),
        # Every one of these is a single-line cell, so before 2026-08-15 not one
        # of them could be centred and all four arrived flush left.
        ("every cell of a centred column is centred", all(centred)),
        ("a flush-left column in the same table is not centred",
         not any(flush)),
    ]


def case_divider_through_a_space():
    """A rule between two cells passes through the space, not between glyphs.

    Reported 2026-08-07: a handover table pasted into Sheets with its "S No."
    column empty and every serial number glued to the task beside it -- "1 Fleet
    Intelligence Chatbot Testing" in one cell -- so every column after it sat
    one place out of step.

    `split_at_dividers` exists for exactly this and could almost never fire.
    It looked for the divider in the white *between* two character boxes, and
    MuPDF's character boxes tile: each ends precisely where the next begins, so
    there is no white between them to find. The white between two cells is the
    space character's own box. Here "1" ends at 87.0, "F" starts at 93.0, the
    space owns 87.0-93.0 and the drawn divider is at 90.0 -- inside a character,
    which the old test read as a strike-through.

    Built rather than shipped as a fixture, so the geometry the case turns on is
    stated in the test instead of hidden in a binary.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_divider_case.pdf"
    doc = fitz.open()
    page = doc.new_page(width=792, height=400)
    cols = [40, 90, 240, 470, 640, 740]
    rows = [40, 62, 84, 106]
    for x in cols:
        page.draw_line((x, rows[0]), (x, rows[-1]), width=0.6)
    for y in rows:
        page.draw_line((cols[0], y), (cols[-1], y), width=0.6)
    for i, text in enumerate(["S No.", "Task", "Subtask", "Notes", "Handover"]):
        page.insert_text((cols[i] + 3, rows[0] + 15), text, fontsize=9)
    data = [
        ("1", "Fleet Intelligence Chatbot Testing", "Deploying the bot", "",
         "Not needed"),
        ("2", "Voice Analytics Dashboard", "Storing call data",
         "Fetched from the API", "Given to Priyansh"),
    ]
    for r, row in enumerate(data):
        y = rows[r + 1] + 15
        # Right-aligned against the divider, which is what puts the number and
        # the text into one span in the first place.
        width = fitz.get_text_length(row[0], fontsize=9)
        page.insert_text((cols[1] - 3 - width, y), row[0], fontsize=9)
        for i, text in enumerate(row[1:], start=1):
            if text:
                page.insert_text((cols[i] + 3, y), text, fontsize=9)
    doc.save(str(path))

    out = []
    for profile in ("document", "spreadsheet"):
        result = process(capture_page(path, 0), profile=profile)
        rows_out = [
            line.split("\t") for line in result.rendered.text.splitlines() if line
        ]
        body = [r for r in rows_out if r and r[0] in ("1", "2")]
        out += [
            (f"[{profile}] integrity holds", result.integrity_ok),
            (f"[{profile}] the drawn grid is read as a table", result.tables == 1),
            # The number in its own cell, and nothing of the task with it.
            (f"[{profile}] the serial number keeps its own column",
             len(body) == 2 and all(
                 r[0] in ("1", "2") and r[1].startswith(
                     ("Fleet", "Voice")) for r in body)),
            (f"[{profile}] every row has all five columns",
             bool(rows_out) and all(len(r) == 5 for r in rows_out)),
            # An empty cell has to hold its place or everything after it shifts.
            (f"[{profile}] an empty cell still occupies its column",
             len(body) == 2 and body[0][3] == ""),
        ]
    path.unlink(missing_ok=True)
    return out


def case_block_wide_column():
    """A column is a property of the block, not of the row it appears in.

    Reported 2026-08-10 against the STAT 310 syllabus, and confirmed in Google
    Docs both before and after. Its top block puts a piece at 297.6 on three
    rows, but "CLASS LOCATION: Howard Keck Hall 100" runs long enough that only
    21.7pt of white is left before that column -- under the 27.25 `set_apart`
    needs -- so that row was not a stop row, and the paste read

        CLASS LOCATION: Howard Keck Hall 100 DROP-IN STUDY: Peer-led, ...

    as one sentence, with the room apparently called "Howard Keck Hall 100
    DROP-IN STUDY". The other two rows became one-row tables, so the same
    column arrived at three different x in Docs.

    Built rather than shipped, so the one measurement it turns on is stated
    here: the long row's gap is placed *between* one em and `TAB_STOP_MIN_EMS`,
    the only band where the old rule and the new one disagree. The fourth row
    is set a group's worth of white below the third, which no paragraph can
    carry once the rows share a table (`_row_spacing`).
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_block_column_case.pdf"
    size, left, right = 11.0, 72.0, 540.0
    long_label = "CLASS LOCATION: Howard Keck Hall 100"
    # The column sits a hair over one em past the longest left-hand entry, so
    # the gap is too narrow to be a stop and too wide for the two to touch.
    gap = size * 2.0
    column = left + fitz.get_text_length(long_label, fontsize=size) + gap
    rows = [
        (73.0, "EMAIL: jmh3@example.edu", "TAS:"),
        (91.0, "OFFICE: Maxfield 224", "OFFICE HOURS: by appointment"),
        (109.0, long_label, "DROP-IN STUDY: peer led"),
        # A group break: 19pt where the rows above are 18 apart.
        (146.0, "PIN CODE: 100001", "NOMINEE: none"),
    ]
    # A bullet hangs a little right of the column its own text belongs to, far
    # enough to look like a column of its own (`STOP_COL_TOL` is 4pt). It must
    # not open one, or this row cuts in a different place from every row above
    # it and Google Docs gives the section two different right-hand edges.
    bullet_indent = size * 0.62
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((left, 40.0), "Course information for the term", fontsize=size)
    for y, label, value in rows:
        page.insert_text((left, y), label, fontsize=size)
        page.insert_text((column, y), value, fontsize=size)
    page.insert_text((left, 164.0), "PHONE: 5550100123", fontsize=size)
    page.insert_text((column + bullet_indent, 164.0), "• Mon, 3:30-5:00pm",
                     fontsize=size)
    page.insert_text((left, 200.0), "A closing sentence well below the block.",
                     fontsize=size)
    doc.save(str(path))

    result = process(capture_page(path, 0))
    html = result.rendered.html
    cells_by_row = rows_of(html)
    path.unlink(missing_ok=True)

    def row_holding(needle):
        for row in re.findall(r"<tr>(.*?)</tr>", html, re.S):
            if needle in row:
                return [re.sub(r"<[^>]+>", "", c)
                        for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        return []

    long_row = row_holding("Howard Keck Hall")
    return [
        ("integrity holds", result.integrity_ok),
        # The reported symptom, named.
        ("the long row's two halves are separate cells", len(long_row) == 2),
        ("neither half swallows the other",
         bool(long_row)
         and "DROP-IN" not in long_row[0]
         and "Howard Keck" not in long_row[-1]),
        # One table, so Google Docs gives the column one position rather than
        # sizing three tables from their own contents.
        ("all five rows share one table", len(cells_by_row) == 5),
        ("every row has the same number of cells",
         len({len(r) for r in cells_by_row}) == 1),
        # The bullet's own hang is not a column: every row must cut at the same
        # place, or the destination sizes them independently.
        ("the bullet's hang does not open a column of its own",
         len({re.search(r'width="(\d+)%"', c).group(1)
              for row in re.findall(r"<tr>(.*?)</tr>", html, re.S)
              for c in re.findall(r"<td[^>]*>", row)[-1:]
              if re.search(r'width="(\d+)%"', c)}) == 1),
        # `_row_spacing`: the white a form draws between two groups, which
        # `spaced()` cannot reach once the rows are inside one table.
        ("the group break survives inside the table",
         "padding-top:1" in html or "padding-top:2" in html),
    ]


def case_message_profile():
    """The same selection composed for a chat window.

    A chat window has no typeface, no colour, no indent and no table. What it
    does have is a face in which every character is the same width, reachable
    between triple backticks -- so a table can be rebuilt out of padding and
    pipes, and that is the only reason this profile exists at all.

    The assertion that matters is the third: the pipes must land on the *same
    character position* on every line of the block. Checking that a pipe exists
    would pass on a table whose columns are ragged, which is the whole defect
    this form can have.
    """
    if not TRANSCRIPT.exists():
        return [("transcripts present", True)]
    from collections import Counter

    from switch.emit import MESSAGE_MAX_WIDTH
    from switch.model import fold

    # Through the daemon, since a profile that never reaches a hotkey is not a
    # profile. Its key is the one thing the user actually presses.
    from switch import daemon as daemon_mod

    assert daemon_mod.PROFILE_FOR_KEY[daemon_mod.KEY_W] == "message"
    log = daemon_mod.Log(Path("/dev/null"), echo=False)
    fixed = capture_page(TRANSCRIPT, 0)
    original = daemon_mod.capture
    daemon_mod.capture = lambda *a, **k: fixed
    try:
        through_daemon, _, _ = daemon_mod.run_capture(False, log, "message")
    finally:
        daemon_mod.capture = original

    r = through_daemon
    text = r.rendered.text
    checks = [("the content check holds", r.integrity_ok)]

    # Nothing rich is offered. A chat client that read an HTML form would take
    # it and discard every one of the decisions below.
    checks.append(("no rich form is offered", r.rendered.html == ""))

    # By content, not by position: aligned rows elsewhere on the page are
    # blocks too now, and "the first one" silently became a different table.
    blocks = re.findall(r"```\n(.*?)\n```", text, re.S)
    subject = [b for b in blocks if "Subject Name" in b]
    checks.append((f"the subject table is fenced for a same-width face "
                   f"({len(blocks)} block(s) on the page)", len(subject) == 1))
    if subject:
        rows = [line for line in subject[0].split("\n") if line.strip()]
        positions = {tuple(i for i, c in enumerate(row) if c == "|") for row in rows
                     if "|" in row}
        checks.append((f"every pipe lands on one column ({len(rows)} rows)",
                       len(positions) == 1 and len(next(iter(positions))) == 2))
        # A ruled-off header, and the figures against their right edge -- the
        # two things that make it read as a table rather than as lines that
        # happen to line up.
        checks.append(("the header is ruled off", any(set(r) <= set("-+") for r in rows)))
        numbered = [r for r in rows if r.lstrip().startswith(("1 |", "10 |"))]
        checks.append(("the number column is set against its right edge",
                       any(r.startswith("  ") for r in numbered)))
        checks.append((f"no line is wider than {MESSAGE_MAX_WIDTH}",
                       max(len(r) for r in rows) <= MESSAGE_MAX_WIDTH))

    # Emphasis is characters here, not style, and the markers have to touch the
    # word or WhatsApp reads them as literal asterisks.
    marked = re.findall(r"\*([^*\n]+)\*", text)
    checks.append((f"bold is written as characters ({len(marked)} span(s))",
                   bool(marked) and all(m == m.strip() for m in marked)))
    checks.append(("no bullet is wrapped in emphasis", "*•*" not in text))

    # SR-1 over the one representation that ships: every character of the
    # selection is present, and everything this form added is enumerated.
    want = Counter(fold(fixed.text)) + Counter(fold(r.rendered.added_markers))
    got = Counter(fold(text))
    checks.append(("nothing is dropped", not (want - got)))
    checks.append(("nothing arrives undeclared", not (got - want)))

    # A table too wide to align gives up its shape, not its readability -- and
    # the header may only become a label when it looks like one.
    from switch.emit import _looks_like_labels, _message_rows, _padded_table

    # A verbose column is narrow, not impossible: it wraps. Refusing it is what
    # sent the STAT 310 course schedule to WhatsApp as a list of labelled stacks
    # when its four columns would have held perfectly well.
    wide = [["a bb ccc dddd " * 4, "e ff ggg " * 4, "h ii jjj " * 4]] * 3
    wrapped = _padded_table(wide, False)
    checks.append(("a verbose column wraps rather than losing the table",
                   wrapped is not None))
    if wrapped:
        widest = max(len(l) for l in wrapped[0].split("\n"))
        checks.append((f"and it still fits the width ({widest})",
                       widest <= MESSAGE_MAX_WIDTH))
    # What genuinely cannot be held is too many columns: there is no width left
    # to wrap into.
    # Twelve columns of one character each still fit, and should: what cannot
    # be held is many columns each needing room.
    checks.append(("many narrow columns are still a table",
                   _padded_table([["x"] * 12] * 3, False) is not None))
    checks.append(("many wide columns are refused",
                   _padded_table([["a word or two"] * 12] * 3, False) is None))

    # The page's own line breaks inside a cell are kept, because a fixed-width
    # block has no width of its own to reflow to.
    from switch.emit import _message_rows

    schedule = DOWNLOADS / "STAT 310 Syllabus Spring 2026.pdf"
    if schedule.exists():
        s = process(capture_page(schedule, 7), profile="message")
        found = [b for b in re.findall(r"```\n(.*?)\n```", s.rendered.text, re.S)
                 if "Text Reference" in b]
        checks.append(("the course schedule is a table", len(found) == 1))
        if found:
            rows = found[0].split("\n")
            # The page rules off every week, and once a row can occupy several
            # lines nothing else says where one ends.
            checks.append((f"the rules the page draws are drawn "
                           f"({sum(1 for r in rows if set(r) <= set('-+'))})",
                           sum(1 for r in rows if set(r) <= set("-+")) >= 10))
            # Two days per week, on their own lines, as the page draws them --
            # flattened and re-wrapped they broke as "M (Jan 12) W" / "(Jan 14)".
            checks.append(("a cell keeps the page's own lines",
                           any(r.strip().startswith("| W (Jan 14)")
                               or "| W (Jan 14)" in r for r in rows)))
            checks.append(("no line runs past the width",
                           max(len(r) for r in rows) <= MESSAGE_MAX_WIDTH))
            checks.append(("the schedule holds together", s.integrity_ok))

        # The load-bearing distinction: a separator is a rule, and the page
        # either draws one or it does not. The letter-grade scale on page 5 is
        # columns held apart by white space and nothing else -- given pipes and
        # a ruled-off header it read as a bordered table the page never drew.
        five = process(capture_page(schedule, 4), profile="message")
        undrawn = [b for b in re.findall(r"```\n(.*?)\n```", five.rendered.text, re.S)
                   if "B+ [88, 90)" in b]
        checks.append(("the letter-grade scale is a block", len(undrawn) == 1))
        if undrawn:
            checks.append(("no rule is drawn where the page draws none",
                           "|" not in undrawn[0] and "--" not in undrawn[0]))
            # Aligned by padding alone: the second column has to begin at one
            # character position on every line, or the block says nothing that
            # three separate lines would not have said.
            starts = {line.index("B") for line in undrawn[0].split("\n")
                      if "B" in line}
            checks.append((f"and it is still aligned ({sorted(starts)})",
                           len(starts) == 1))
    sentences = [["Paper 1 Paper 2 Listening Paper 2 Reading Paper-3 Home", "x"], ["y", "z"]]
    checks.append(("a first row of sentences is not read as headings",
                   not _looks_like_labels(sentences, 1)))
    checks.append(("a first row of short words is",
                   _looks_like_labels([["S.No", "Subject", "Grade"], ["1", "a", "b"]], 1)))

    # A partial drag: whether a bullet was stored with its item is an accident
    # of the producer, so it must not decide whether the item keeps one.
    resume = newest_resume("EDUCATION", "Multivariable")
    if resume:
        p = process(capture_between(resume, 0, "EDUCATION", "Multivariable"),
                    profile="message")
        # Leading spaces allowed: a bullet sits on whatever step the page puts
        # it on, and the résumé indents its bullets under their heading.
        items = [l for l in p.rendered.text.split("\n") if l.lstrip().startswith("• ")]
        checks.append((f"a partial drag keeps every bullet ({len(items)})", len(items) == 2))
        indents = {len(l) - len(l.lstrip()) for l in items}
        checks.append((f"and both sit on the same step ({indents})", len(indents) == 1))
        checks.append(("the partial selection also holds", p.integrity_ok))
    return checks


def case_docs_profile():
    """Google Docs' own clipboard form, beside the document copy, on ⌥⇧D.

    Docs translates pasted HTML into a private model and drops what that model
    has no slot for -- every Docs row in CLAUDE.md's facts table. Its own copy
    form is that model, and Docs reads it ahead of the HTML when both are
    present. This profile writes it (`gdocs.py`); the ⌥⇧C copy is untouched.

    What is asserted is what the user would look at: a résumé date lands on a
    real right-hand tab stop at the margin; a table has a paragraph on either
    side (the server refuses one that does not); column widths are stated in
    points, fixed; and the characters carried are the rich form's, in order.
    Verified in Docs by pasting, 2026-08-15, on seven test_cases pages.
    """
    import json

    from switch import daemon as daemon_mod
    from switch import gdocs
    from switch.emit import html_text
    from switch.model import fold

    cases = Path(__file__).resolve().parent.parent / "test_cases"
    resume = cases / LOCAL_NAMES.get("resume_case", "resume.pdf")
    grade = cases / "Grade - 12 - 1st Semester Syllabus - 2024-25.pdf"
    iltm = cases / "ILTM Asia Pacific 2026 VIP MEDIA PROGRAMME Final  (1).pdf"
    if not (resume.exists() and grade.exists() and iltm.exists()):
        return [("test_cases present", True)]

    checks = [("⌥⇧D is the docs profile",
               daemon_mod.PROFILE_FOR_KEY[daemon_mod.KEY_D] == "docs")]

    def model(path, page):
        r = process(capture_page(path, page), profile="docs")
        d = r.rendered.docs
        if not d:
            return r, None, "", None
        pairs = gdocs.read_custom_data(d)
        outer = json.loads(pairs[gdocs.SLICE_MIME])
        resolved = json.loads(outer["data"])["resolved"]
        slices = {x["stsl_type"]: x["stsl_styles"] for x in resolved["dsl_styleslices"]}
        return r, resolved, resolved["dsl_spacers"], slices

    plain = process(capture_page(resume, 0))
    r, resolved, text, slices = model(resume, 0)
    checks.append(("document profile carries no Docs form", plain.rendered.docs is None))
    checks.append(("docs profile carries one", r.rendered.docs is not None))
    checks.append(("docs profile renders the same HTML as ⌥⇧C",
                   r.rendered.html == plain.rendered.html))
    if resolved is None:
        return checks + [("Docs form built", False)]
    stops = [
        t for ps in slices["paragraph"] if ps
        for t in ps["ps_ts"]["cv"]["opValue"]
    ]
    checks.append(("a right-hand tab stop sits on the right margin (468pt)",
                   any(t["tbs_al"] == 2 and abs(t["tbs_of"] - 468.0) < 0.6 for t in stops)))
    checks.append(("a résumé date follows a tab on its own line",
                   "\tDec 2025 \u2013 Present\n" in text))
    checks.append(("every paragraph end carries a paragraph style",
                   all(slices["paragraph"][i] is not None
                       for i, ch in enumerate(text) if ch == "\n")))
    stripped = "".join(c for c in text if c not in "\x10\x11\x12\x1c\x0b")
    checks.append(("the characters carried are the rich form's, in order",
                   fold(stripped) == fold(html_text(r.rendered.html))))
    checks.append(("bullets are lists, not literal markers",
                   any(ls and ls.get("ls_id") for ls in slices["list"])
                   and "\u2022" not in stripped))

    r, resolved, text, slices = model(grade, 1)
    checks.append(("a table is not the first thing in the payload",
                   bool(text) and not text.startswith("\x10")))
    checks.append(("a table is followed by a paragraph",
                   "\x11\n\n" in text or ("\x11" in text and not text.endswith("\x11\n"))))
    checks.append(("every cell carries a cell style",
                   text.count("\x1c") == sum(1 for c in slices["cell"] if c) > 0))
    checks.append(("every row carries a row style",
                   text.count("\x12") == sum(1 for c in slices["row"] if c) > 0))

    r, resolved, text, slices = model(iltm, 0)
    tbls = [t for t in slices["tbl"] if t]
    cols = tbls[0]["tbls_cols"]["cv"]["opValue"] if tbls else []
    checks.append(("column widths are fixed points summing to the body width",
                   bool(cols) and all(c["col_wt"] == 0 for c in cols)
                   and abs(sum(c["col_wv"] for c in cols) - 468.0) < 1.0))
    checks.append(("the time column is the narrow one",
                   bool(cols) and cols[0]["col_wv"] < cols[-1]["col_wv"] / 3))
    # A merged day-header row: the spanning cell says so and the cell it
    # covers is still there, empty, with both spans 0. Without the covered
    # cell Docs draws the header short and the row ragged.
    rows = [row for row in text.split("\x12")[1:]] if "\x10" in text else []
    cell_styles = [c for c in slices["cell"] if c]
    checks.append(("every table row carries the same number of cells",
                   bool(rows) and len({row.count("\x1c") for row in rows}) == 1))
    checks.append(("a merged row is a spanning cell plus a covered one",
                   any(c["cell_cs"] == 2 for c in cell_styles)
                   and any(c["cell_cs"] == 0 and c["cell_rs"] == 0 for c in cell_styles)))
    rule_slots = [i for i, x in enumerate(slices["horizontal_rule"]) if x is not None]
    checks.append(("a rule between blocks is a border, a rule before a table is Docs' own",
                   all(text[i] == "-" for i in rule_slots)
                   and any(ps and ps.get("ps_bt") for ps in slices["paragraph"])))
    return checks


def case_inset_cell_edges():
    """A Word table whose column dividers start a cell margin below each rule.

    Word draws each row's cell borders on their own, and on this timetable
    every divider begins 5.3pt (its default 0.08in cell margin) below the row's
    top rule and meets the bottom rule exactly. Requiring both ends within 2pt
    made every row its own one-row grid, and a fully ruled five-row table
    pasted as loose lines -- on both routes, since the HTML never saw a table.

    The bridging test now bounds the widest undrawn stretch of the band by
    that margin (`BRIDGE_INSET`) instead. Measured over 7,343 ruled pages: no
    page loses a table or a row; 1,925 pages that had none gain one, almost
    all Cambridge mark schemes drawn the same way. Two totals blocks under a
    Common Data Set table, whose edges reach both rules in pieces 35pt apart,
    stay separate -- that is the hole bound doing its job.
    """
    import re

    cases = Path(__file__).resolve().parent.parent / "test_cases"
    grade = cases / "Grade - 12 - 1st Semester Syllabus - 2024-25.pdf"
    if not grade.exists():
        return [("test_cases present", True)]
    r = process(capture_page(grade, 4))
    rows = [len(re.findall(r"<tr>", t)) for t in re.findall(r"<table.*?</table>", r.rendered.html, re.S)]
    checks = [
        ("page 5 is read as one drawn table", r.tables == 1),
        ("with its five rows", rows == [5]),
        ("and six columns", bool(rows) and len(re.findall(r"<td", re.findall(r"<tr>.*?</tr>", r.rendered.html, re.S)[0])) == 6),
        ("nothing left flat", not any("left flat" in w for w in r.warnings)),
    ]
    cds = Path.home() / "Downloads" / "common_data_set.pdf"
    if cds.exists():
        r2 = process(capture_page(cds, 2))
        counts = [len(re.findall(r"<tr>", t)) for t in re.findall(r"<table.*?</table>", r2.rendered.html, re.S)]
        checks.append(("a totals block under a table does not fuse into it (two tables, not one)",
                       r2.tables == 2 and max(counts) <= 9))
    return checks


def case_column_layout():
    """Side-by-side stacks laid out as columns, on the docs route only.

    The syllabus's contact block is two independent stacks; read as pairs, the
    second line of OFFICE HOURS and of DROP-IN STUDY landed at the left margin
    (the screenshot that started this). On the docs profile the region is now
    one borderless table with a cell per column, each cell a document, judged
    on evidence the pairs form cannot use: a right-only row or a wrapped
    continuation inside a column (`columns.py`).

    What must *not* become columns is asserted just as hard: the arrival card
    (pairs with left-only rows -- its values changed weight and colour under
    their labels, so nothing wraps), a list marker beside its wrapped item,
    and a region whose words would not fit the width Docs gives the column
    (the 1366pt bank statement's header). And ⌥⇧C is untouched.
    """
    import re

    cases = Path(__file__).resolve().parent.parent / "test_cases"
    syllabus = cases / "STAT 310 Syllabus Spring 2026.pdf"
    card = cases / "SGArrivalCard_280620261626.pdf"
    constitution = cases / "Constitution_2025_-_2026_[Amendment].pdf"
    bank = cases / "AU Bank Statement Dec24.pdf"
    if not all(p.exists() for p in (syllabus, card, constitution, bank)):
        return [("test_cases present", True)]

    def layout_tables(html):
        return [
            t for t in re.findall(r"<table.*?</table>", html, re.S)
            if 'border="0"' in t and "<p" in t
        ]

    def cells(table):
        return [re.sub(r"<[^>]+>", " ", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", table, re.S)]

    r = process(capture_page(syllabus, 0), profile="docs")
    tables = layout_tables(r.rendered.html)
    checks = [("the syllabus contact block is one column region", len(tables) == 1)]
    if tables:
        left, right = cells(tables[0])[:2]
        checks.append(("its right cell holds the right stack, wraps and all",
                       all(k in right for k in ("TA", "FFICE", "OURS", "exam days", "ROP", "sions"))))
        checks.append(("its left cell holds the left stack",
                       "NSTRUCTOR" in left and "OCATION" in left and "TA" not in left.split("NSTRUCTOR")[0]))
    checks.append(("Unit 4 keeps its indent as a paragraph",
                   bool(re.search(r"<p[^>]*margin-left:2[12](\.\d)?pt[^>]*>(<[^>]+>)*Unit 4", r.rendered.html))))
    plain = process(capture_page(syllabus, 0))
    checks.append(("⌥⇧C is unchanged: no column region on the document profile",
                   not layout_tables(plain.rendered.html)))
    r = process(capture_page(card, 1), profile="docs")
    checks.append(("the arrival card stays pairs (values under labels are not wraps)",
                   not layout_tables(r.rendered.html)))
    r = process(capture_page(constitution, 3), profile="docs")
    checks.append(("a hanging list marker is not a column",
                   not layout_tables(r.rendered.html)))
    r = process(capture_page(bank, 0), profile="docs")
    checks.append(("a region whose words would not fit its Docs column is kept as rows",
                   any("kept as rows" in w for w in r.warnings) and not layout_tables(r.rendered.html)))

    # The live capture that failed: a drag down page 5, pointer never right of
    # the "B+" it ended on. `confine_to_column` dropped `F [0, 60)` and
    # ". For" as a column the pointer never entered -- eleven characters, and
    # the grade scale came out four columns wide.
    import fitz
    from switch.evidence import extract_runs

    # The drag went from the top-left corner to the centred page number, so
    # the pointer's extent ends at x=300 and the corridor at x=430 was never
    # crossed. Old rule: 1722 of 1733. Now: 1733.
    doc = fitz.open(str(syllabus))
    runs = extract_runs(doc, 4)
    number = [r for r in runs if r.text.strip() == "5"][-1]
    drag = process(_drag_capture(
        syllabus, 4, (10, 10),
        (number.bbox[2], (number.bbox[1] + number.bbox[3]) / 2),
        capture_page(syllabus, 4).text,
    ), profile="docs")
    checks.append(("a drag down page 5 keeps the last grade column and the end of the sentence",
                   "F [0, 60)" in drag.rendered.text and ". For example" in drag.rendered.text
                   and drag.recovered >= drag.reported))
    # Since 2026-08-17 the level grade scale goes out as three rows of five
    # (`Band("rows")`, drawn by `_aligned_rows_html` at the band's width --
    # cells hold inline pieces, not paragraphs), so the columns are counted on
    # its first row.
    grade = [
        t for t in re.findall(r"<table.*?</table>", drag.rendered.html, re.S)
        if 'border="0"' in t and "A+" in t
    ]
    first_row = re.search(r"<tr>(.*?)</tr>", grade[0], re.S).group(1) if grade else ""
    checks.append(("and the grade scale is five columns",
                   bool(grade) and len(cells(first_row)) == 5))
    return checks


def case_faces_and_scripts():
    """The face and size the file states, on the pages that showed otherwise.

    The syllabus is set in NimbusSanL, a Helvetica clone MuPDF flags serif, and
    pasted in Times New Roman on every route. The I-20's typewritten values are
    `CourierNewPSMT`; the Docs form matched names with spaces and fell to
    Arial. And its 8pt "CONTINUED ATTENDANCE" arrived as a superscript, riding
    on a lone 10pt space -- a script needs text to ride on.
    """
    import re

    from switch.gdocs import _font_name

    cases = Path(__file__).resolve().parent.parent / "test_cases"
    syllabus = cases / "STAT 310 Syllabus Spring 2026.pdf"
    i20 = cases / LOCAL_NAMES.get("i20_case", "i20.pdf")
    if not (syllabus.exists() and i20.exists()):
        return [("test_cases present", True)]
    checks = [
        ("CourierNew reaches Docs as Courier New",
         _font_name("'CourierNew', 'SF Mono', Menlo, monospace") == "Courier New"),
        ("Times reaches Docs as Times New Roman",
         _font_name("'Times', 'Times New Roman', Times, serif") == "Times New Roman"),
    ]
    r = process(capture_page(syllabus, 0))
    stacks = re.findall(r"font-family:&#x27;NimbusSanL&#x27;, &#x27;([^&]+)&#x27;", r.rendered.html)
    checks.append(("NimbusSanL falls back to a sans face, not Times",
                   bool(stacks) and all(s == "Helvetica Neue" for s in stacks)))
    r = process(capture_page(i20, 0))
    checks.append(("no run on the I-20 is a superscript",
                   "vertical-align:super" not in r.rendered.html))
    i = r.rendered.html.find("CONTINUED ATTENDANCE")
    checks.append(("CONTINUED ATTENDANCE is set at its own 8pt",
                   i > 0 and "font-size:8.0pt" in r.rendered.html[max(0, i - 400):i]))

    # Page 3: two columns of run-in-headed paragraphs a blank line apart. The
    # line before AUTHORIZATION reaches the column edge and its next word is
    # long, so the margin test read a wrap; the blank line says otherwise.
    r = process(capture_page(i20, 2), profile="docs")
    paras = re.findall(r"<p[^>]*>(.*?)</p>", r.rendered.html, re.S)
    starts = [re.sub(r"<[^>]+>", "", x)[:30] for x in paras]
    checks.append(("AUTHORIZATION TO RELEASE opens its own paragraph",
                   any(x.startswith("AUTHORIZATION TO RELEASE") for x in starts)))
    checks.append(("so does ENDORSEMENT OF PAGE 2",
                   any(x.startswith("ENDORSEMENT OF PAGE 2") for x in starts)))

    # And the capture that lost the top of the left column: a click mid-page,
    # then select-all, then the hotkey -- a stale drag naming three quarters
    # of what Preview reported. 5417 of 7257 came back; the report is larger
    # than the drag by far more than Preview's own noise, so the drag is not
    # believed and the exact rung answers.
    import fitz
    from switch.evidence import extract_runs

    doc = fitz.open(str(i20))
    rect = doc[2].rect
    mid = next(x for x in extract_runs(doc, 2) if "consular officer for a new" in x.text)
    stale = process(_drag_capture(
        i20, 2, (mid.bbox[0] + 1, (mid.bbox[1] + mid.bbox[3]) / 2),
        (rect.width - 10, rect.height - 10), capture_page(i20, 2).text,
    ), profile="docs")
    checks.append(("a stale drag naming three quarters of the report is not believed",
                   stale.recovered == stale.reported and "drag-geometry" not in stale.layers
                   and stale.rendered.text.startswith("Department of Homeland Security")))
    part = capture_between(i20, 2, "consular officer for a new", "Page 3 of 3").text
    real = process(_drag_capture(
        i20, 2, (mid.bbox[0] + 1, (mid.bbox[1] + mid.bbox[3]) / 2),
        (rect.width - 10, rect.height - 10), part,
    ), profile="docs")
    checks.append(("a real partial drag with a matching report still takes the drag route",
                   "drag-geometry" in real.layers and real.recovered >= real.reported))
    return checks



def case_web_links():
    """A web link on the page is a link in the paste; a jump inside the PDF is not.

    Built rather than shipped, so the geometry is stated here: one line, the
    words "Wikipedia article" under a URI link, "page 2" under a GOTO link.
    The HTML route wraps the linked words in `<a href>` (`attach_links`); on
    ⌥⇧D Docs reads its own form ahead of the HTML, which carried no link at
    all -- Docs keeps links in a slice of their own, opened with the address
    at the first character and closed with `null` after the last (measured
    2026-08-16 by copying an auto-linked URL out of Docs).
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_link_case.pdf"
    doc = fitz.open()
    doc.new_page(width=612, height=200)
    doc.new_page(width=612, height=200)
    page = doc[0]  # a second `new_page` orphans an earlier page handle
    y = 60
    parts = [("See the ", None), ("Wikipedia article", "https://en.wikipedia.org/wiki/Bomb"),
             (" and ", None), ("page 2", "goto"), (" for details.", None)]
    x = 72
    for text, target in parts:
        width = fitz.get_text_length(text, fontsize=11)
        page.insert_text((x, y), text, fontsize=11)
        rect = fitz.Rect(x, y - 10, x + width, y + 3)
        if target == "goto":
            page.insert_link({"kind": fitz.LINK_GOTO, "from": rect, "page": 1})
        elif target:
            page.insert_link({"kind": fitz.LINK_URI, "from": rect, "uri": target})
        x += width
    doc.save(str(path))

    r = process(capture_page(path, 0), profile="docs")
    html = r.rendered.html
    anchors = re.findall(r'<a href="([^"]*)">(.*?)</a>', html, re.S)
    texts = [re.sub(r"<[^>]+>", "", t) for _, t in anchors]
    from switch import gdocs

    data, _, _ = gdocs.slice_from_html(html)
    res = data["resolved"]
    text = res["dsl_spacers"]
    link_slice = next(
        s for s in res["dsl_styleslices"] if s["stsl_type"] == "link"
    )["stsl_styles"]
    opens = [
        (i, v["lnks_link"]["ulnk_url"])
        for i, v in enumerate(link_slice)
        if v and v.get("lnks_link")
    ]
    closes = [i for i, v in enumerate(link_slice) if v and v.get("lnks_link") is None]
    start = text.find("Wikipedia article")
    end = start + len("Wikipedia article")
    return [
        ("integrity holds", r.integrity_ok),
        ("the web link is an anchor in the HTML",
         anchors and anchors[0][0] == "https://en.wikipedia.org/wiki/Bomb"),
        ("the anchor covers the linked words and no others",
         texts == ["Wikipedia article"]),
        ("the jump inside the PDF is not made into a web address",
         not any("page 2" in t for t in texts)),
        ("Docs' form opens the link on the first linked character",
         opens == [(start, "https://en.wikipedia.org/wiki/Bomb")]),
        ("...and closes it after the last",
         end in closes),
        ("the Docs form is offered", bool(r.rendered.docs)),
    ]


def case_table_beside_text():
    """A drawn table on the left with a column of prose to its right stays
    beside it (⌥⇧D).

    Reported 2026-08-17 on the CXO brief's TAT section: the Delay/Trips table
    pasted first and the three paragraphs beside it pasted *under* it, pushed
    right by a 208pt indent -- the whole right column placed wrong. The
    side-by-side code refused any row holding a drawn table's line, so a
    table beside prose could never be a band. Now the table is one solid piece
    for the corridor test (`columns.Opaque`) and the band becomes the drawn
    table plus one borderless cell spanning every row (`Table.beside`,
    `rowspan`), which is how a person puts text next to a table in Docs.

    Built rather than shipped: a 3x4 ruled table at the left, four lines of
    prose at the right, on one page.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_beside_case.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=300)
    cols = [50, 110, 170, 230]
    rows = [60, 78, 96, 114, 132]
    for x in cols:
        page.draw_line((x, rows[0]), (x, rows[-1]), width=0.6)
    for y in rows:
        page.draw_line((cols[0], y), (cols[-1], y), width=0.6)
    grid = [["Delay", "Trips", "Share"], ["<4h", "57", "1.3%"],
            ["4-8h", "206", "4.6%"], ["8-12h", "708", "15.9%"]]
    for r, row in enumerate(grid):
        for c, text in enumerate(row):
            page.insert_text((cols[c] + 4, rows[r] + 12), text, fontsize=9)
    prose = [
        "The cliff is at twelve hours. The four to eight hour slab holds",
        "only two hundred trips but the next holds nearly two thousand,",
        "which is one overnight halt. Enforcing a single dispatch rule",
        "should move about fourteen hundred trips back to on-time.",
    ]
    for i, line in enumerate(prose):
        page.insert_text((260, 72 + 13 * i), line, fontsize=9)
    doc.save(str(path))

    r = process(capture_page(path, 0), profile="docs")
    html = r.rendered.html
    tables = re.findall(r"<table[^>]*>.*?</table>", html, re.S)
    first = tables[0] if tables else ""
    cells = re.findall(r"<td([^>]*)>(.*?)</td>", first, re.S)
    span = [c for c in cells if 'rowspan="4"' in c[0]]
    beside_text = re.sub(r"<[^>]+>", "", span[0][1]) if span else ""
    from switch import gdocs

    data, _, _ = gdocs.slice_from_html(html)
    res = data["resolved"]
    cell_styles = next(
        s for s in res["dsl_styleslices"] if s["stsl_type"] == "cell"
    )["stsl_styles"]
    spanning = [c for c in cell_styles if c and c.get("cell_rs") == 4]
    return [
        ("integrity holds", r.integrity_ok),
        ("one table", len(tables) == 1),
        ("the prose is one cell spanning every row of the table", len(span) == 1),
        ("...on the first row, after the drawn columns",
         bool(cells) and cells[3:4] == span),
        ("...holding the whole of the text beside the table",
         "cliff is at twelve hours" in beside_text
         and "back to on-time" in beside_text),
        ("nothing of the prose comes after the table",
         "on-time" not in html.split("</table>")[-1]),
        ("Docs' form spans the cell over the four rows and states no border",
         len(spanning) == 1 and spanning[0].get("cell_bl_i") is False
         and spanning[0]["cell_bl"]["brdr_w"] == 0),
        ("the Docs form is offered", bool(r.rendered.docs)),
    ]


def case_level_rows():
    """Two side-by-side cards whose rows are level are laid out in rows, not
    as two stacks (⌥⇧D).

    Reported 2026-08-17 on the chemistry syllabus's exam cards: laid out as
    two stacks, each cell piled its own lines from its top, so the sides
    drifted apart in Word and Docs alike and a "30%" set apart on the marks
    line floated up beside the header. The stack verdict came from a wrap
    that was not one -- the card's own longest line reaching its own edge,
    with the next line under it -- and every row of the region was level
    across the gap, which a real wrap can never be. Level rows go out as one
    table with a row per line at the measured widths (`_is_stack` "wrap" plus
    `_level`, `Band("rows")`), the way the tab-stop path already keeps rows
    level, without giving up the columns' widths.

    The counter-case is built beside it: a two-line question answered once,
    twice over (the arrival card's health declaration) -- the continuation
    line has nothing beside it, so that is a real wrap and stays two stacks.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_level_rows_case.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=500)
    # Two cards, five level rows each. The left card's longest line ends 8pt
    # short of the gap, so "Externally assessed" under it reads as a wrap.
    left, right, y0, pitch = 60, 330, 60, 18
    card_l = ["Paper 1: Multiple Choice", "45 minutes", "40 marks",
              "40 four-option multiple-choice questions", "Externally assessed"]
    card_r = ["Paper 3: Theory", "1 hour 15 minutes", "80 marks 50%",
              "Short-answer and structured questions", "Externally assessed"]
    for i, (a, b) in enumerate(zip(card_l, card_r)):
        page.insert_text((left, y0 + i * pitch), a, fontsize=10)
        page.insert_text((right, y0 + i * pitch), b, fontsize=10)
    # "30%" set apart on the marks line, right-aligned inside the left card.
    page.insert_text((290, y0 + 2 * pitch), "30%", fontsize=10)
    # The counter-case: two two-line questions, each answered on its first line.
    qy = 260
    q1a = "Do you currently have fever, cough, shortness of breath, headache,"
    # The answer sits 12pt past the first line's end: "vomiting," would not
    # have fitted, so the second line is a continuation -- with nothing beside it.
    answer_x = left + fitz.get_text_length(q1a, fontsize=10) + 12
    for k, (q1, q2) in enumerate([
        (q1a, "vomiting, dizziness or rash?"),
        ("Have you visited any of the listed countries in Africa in the last",
         "6 days prior to your arrival in Singapore?"),
    ]):
        page.insert_text((left, qy + k * 2 * pitch), q1, fontsize=10)
        page.insert_text((left, qy + k * 2 * pitch + pitch), q2, fontsize=10)
        page.insert_text((answer_x, qy + k * 2 * pitch), "NO", fontsize=10)
    doc.save(str(path))

    r = process(capture_page(path, 0), profile="docs")
    html = r.rendered.html
    tables = re.findall(r"<table[^>]*>(.*?)</table>", html, re.S)
    rows_of = [re.findall(r"<tr>(.*?)</tr>", t, re.S) for t in tables]
    cards = next((rows for rows in rows_of if len(rows) == 5), None)
    def cell_texts(row):
        return [re.sub(r"<[^>]+>", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
    marks_row = next((cell_texts(rw) for rw in (cards or []) if "40 marks" in rw), [])
    warned_rows = [w for w in r.warnings if "rows of" in w]
    warned_cols = [w for w in r.warnings if "columns of independent text" in w]
    q_table = next((rows for rows in rows_of if any("Do you currently" in rw for rw in rows)), None)
    q_cells = cell_texts(q_table[0]) if q_table else []
    return [
        ("integrity holds", r.integrity_ok),
        ("the cards are one table with a row per line",
         cards is not None and len(warned_rows) == 1),
        ("...five rows, level: each row holds both cards' lines",
         cards is not None and all(len([t for t in cell_texts(rw) if t]) >= 2 for rw in cards)),
        ("the 30% stays on the marks row, between the two cards",
         marks_row[:1] == ["40 marks"] and "30%" in marks_row and "80 marks 50%" in marks_row),
        ("the two-line questions stay two stacks (a real wrap): one row, "
         "questions in one cell and both answers in the other",
         len(warned_cols) == 1 and q_table is not None and len(q_table) == 1
         and len(q_cells) == 2 and q_cells[1].split() == ["NO", "NO"]),
        ("the Docs form is offered", bool(r.rendered.docs)),
    ]


def case_repeated_values():
    """Two identical values under two labels are two entries, not one wrapped line.

    Built rather than shipped, after an invoice's "Date of issue  June 11,
    2026" / "Date due  June 11, 2026": both dates end on the same point because
    the region's edge *is* them, so on ⌥⇧D the second read as the first's
    overflow twice over -- once in `columns._is_stack` (making the rows two
    columns) and once inside the cell (`build_paragraphs` fusing the two dates
    into "June 11, 2026 June 11, 2026"), and the columns table was then given
    24% of the body, so every word in it wrapped.
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / "switch_repeat_case.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=200)
    page.insert_text((30, 60), "Invoice number GE9G1D4Z-0015", fontsize=9)
    for y, label in ((74, "Date of issue"), (88, "Date due")):
        page.insert_text((30, y), label, fontsize=9)
        page.insert_text((104, y), "June 11, 2026", fontsize=9)
    page.insert_text((30, 140), "Cursor", fontsize=9)
    page.insert_text((250, 140), "Bill to", fontsize=9)
    doc.save(str(path))

    r = process(capture_page(path, 0), profile="docs")
    html = r.rendered.html
    visible = re.sub(r"<[^>]+>", " ", html)
    visible = " ".join(visible.split())
    tables = re.findall(r"<table[^>]*>", html)
    return [
        ("integrity holds", r.integrity_ok),
        ("the two dates stay two entries",
         sum(1 for b in re.findall(r"<(?:p|td)[^>]*>(.*?)</(?:p|td)>", html, re.S)
             if re.sub(r"<[^>]+>", "", b).strip() == "June 11, 2026") == 2),
        # A layout-column table states its width in points, never as a share
        # of the page it came from -- the type does not shrink with the page.
        ("no layout table is sized as a share of the page",
         not any("width:" in t and "%" in re.search(r"width:[^;\"]*", t).group(0)
                 for t in tables if "border-collapse:collapse" in t and "hidden" in t
                 and "margin:0 0 0.5em 0" in t)),
        ("the Docs form is offered", bool(r.rendered.docs)),
    ]


def case_drawn_cards():
    """Boxes drawn one edge at a time are containers; a badge beside its text
    inside one is a framed two-cell table; a strip of cards is one row.

    The CXO brief (`test_cases/`), reported 2026-08-16: six KPI cards pasted
    as three tab-stop rows running off the margin, and the third callout's
    heading fell out of its badge-and-text band. See `_edge_drawn_boxes`,
    `_containers`, the box-border hoist in `_boxed_analysis`, and
    `column_bands`' bounded upward growth.
    """
    path = Path("test_cases") / "MP_Birla_CXO_Brief_FINAL (1).pdf"
    if not path.exists():
        return [("brief present", False)]
    r = process(capture_page(path, 0), profile="docs")
    html = r.rendered.html
    tables = re.findall(r"<table[^>]*>(.*?)</table>", html, re.S)
    cards = [t for t in tables if "19,500" in t and "Stamp Verified" in t]
    card_cells = re.findall(r"<td[^>]*>", cards[0]) if cards else []
    quick = next((t for t in tables if ">QUICK<" in t or "QUICK</b>" in t), "")
    quick_cells = re.findall(r"<td[^>]*>(.*?)</td>", quick, re.S)
    structural = next((t for t in tables if "STRUCTURAL" in t), "")
    return [
        ("integrity holds", r.integrity_ok),
        ("the six cards are one row of six bordered cells",
         len(card_cells) == 6 and all("border" in c and "solid" in c for c in card_cells)),
        ("the QUICK WIN callout is a badge cell beside its heading and text",
         len(quick_cells) == 2 and "QUICK" in quick_cells[0] and "WIN" in quick_cells[0]
         and "MHR tracking pipeline gap" in quick_cells[1]
         and "MHR GPS compliance" in quick_cells[1]),
        ("the badge keeps its tint", "background-color:#e5efeb" in quick),
        ("the callout carries the box's frame on its outer edges",
         "border-left:1px solid" in quick and "border-right:1px solid" in quick),
        # 46.5pt of bold capitals plus Docs' 5pt interior padding and half an
        # em of slack, in a region 478pt wide: at least 11% of it. The corridor
        # midpoint alone gave 10.9% and Docs broke it as "STRUCTURA / L".
        ("STRUCTURAL is not squeezed below its own width",
         (m := re.search(r'width:([\d.]+)%', structural)) is not None
         and float(m.group(1)) >= 11.3),
        ("no box border is drawn as a rule between the callouts",
         html.count("<hr") <= 6),
        ("the Docs form is offered", bool(r.rendered.docs)),
    ]

def case_fix_it_editor():
    """The fix-it page: blocks out to the browser as a tree, an edited tree
    back, the same checks as a capture, then the pasteboard.

    Asserted as the user would see it: an untouched tree renders byte for byte
    what the capture did (both routes); joining the invoice's two header lines,
    turning them into a table, cutting the merged amounts piece and dragging the
    values into a new row yields one more table whose cells hold those values,
    still passing the content check; a tree that drops, repeats or invents a
    piece is refused; and the server refuses a request without its token.
    """
    import json
    import urllib.request

    from switch import editor

    pdf = Path(__file__).resolve().parent.parent / "test_cases" / "JBL Speaker.pdf"
    if not pdf.exists():
        return [("test_cases present", True)]

    checks = []
    sessions = {}
    for profile in ("document", "docs"):
        cap = capture_page(pdf, 0)
        r = process(cap, profile=profile)
        sess = editor.EditSession(
            blocks=r.blocks, captured_runs=r.captured_runs, shading=r.shading,
            profile=r.profile, source=pdf.name, plain_text=cap.text, warnings=r.warnings,
        )
        sessions[profile] = (sess, r)
        tree = editor.to_tree(sess)
        again = editor.finish(sess, editor.from_tree(sess, tree))
        checks.append((f"{profile}: an untouched tree renders the capture's HTML", again.html == r.rendered.html))
        checks.append((f"{profile}: ...and the same Docs form", again.docs == r.rendered.docs))
        checks.append((f"{profile}: every piece has an id and a split map", all(
            "id" in p and "words" in p for b in tree["blocks"] if b["type"] == "paragraph" for row in b["rows"] for p in row
        )))

    sess, r = sessions["document"]
    tree = editor.to_tree(sess)
    tables_before = r.rendered.html.count("<table")

    # The user's edit. Header lines: "Sl. Unit Qty Net ..." and "No Description Price ...".
    def para_with(text):
        for i, b in enumerate(tree["blocks"]):
            if b["type"] == "paragraph" and any(p["text"].strip() == text for row in b["rows"] for p in row):
                return i
        return None

    a, b = para_with("Sl."), para_with("No Description")
    checks.append(("the two header lines are separate paragraphs", a is not None and b == a + 1))
    if a is None or b != a + 1:
        return checks
    rows = tree["blocks"][a]["rows"] + tree["blocks"][b]["rows"]
    n = max(len(rw) for rw in rows)
    table = {"type": "table", "borders": True, "header_rows": 1, "method": "edited", "beside": [],
             "rows": [[{"pieces": [rw[c]] if c < len(rw) else []} for c in range(n)] for rw in rows]}
    table["rows"].append([{"pieces": []} for _ in range(n)])
    tree["blocks"][a:b + 1] = [table]

    # Cut the merged amounts piece where the words break, all the way through.
    merged = next(p for blk in tree["blocks"] if blk["type"] == "paragraph" for row in blk["rows"] for p in row if "CGST" in p["text"])
    sess.blocks = editor.from_tree(sess, tree)
    pid = merged["id"]
    values = []
    while True:
        line = sess.lines[pid]
        offs = editor._word_offsets(line.text)
        if not offs:
            values.append(pid)
            break
        left, right = editor.split_in_session(sess, pid, offs[0])
        values.append(left)
        pid = right
    texts = [sess.lines[v].text for v in values]
    checks.append(("the merged piece cuts into its seven values",
                   texts == ["₹2,372.04", "1", "₹2,372.04", "9%", "CGST", "₹213.48", "₹2,799.00"]))
    tree = editor.to_tree(sess)
    tbl = next(blk for blk in tree["blocks"] if blk["type"] == "table" and blk.get("method") == "edited")
    # Drag them into the empty row, one per column (two in "Qty Net").
    columns = [1, 2, 2, 3, 4, 5, 6]
    for v, col in zip(values, columns):
        for blk in tree["blocks"]:
            if blk["type"] == "paragraph":
                for row in blk["rows"]:
                    row[:] = [p for p in row if p["id"] != v]
        tbl["rows"][-1][col]["pieces"].append({"id": v})
    tree["blocks"] = [blk for blk in tree["blocks"] if blk["type"] != "paragraph" or any(blk["rows"])]
    edited = editor.from_tree(sess, tree)
    out = editor.finish(sess, edited)
    html = out.html
    checks += [
        ("the edit passes the content check", out.integrity_ok and bool(html)),
        ("one more table than the capture had", html.count("<table") == tables_before + 1),
        ("CGST sits in a cell of its own", any("CGST" in c and "₹" not in c for c in html.split("<td")[1:])),
        ("the header row is a header", "<th" in html or "font-weight:bold" in html or "<b>" in html),
        ("plain text still carries every value", all(t in out.text for t in texts)),
    ]
    # And with Docs' own form beside it, on the docs profile.
    # (On ⌥⇧D the header lines already arrive as a rows table, so the edit
    # there is the "Sold By : / Billing Address :" line becoming a table.)
    dsess, _ = sessions["docs"]
    dtree = editor.to_tree(dsess)
    di = next((i for i, blk in enumerate(dtree["blocks"])
               if blk["type"] == "paragraph" and any(len(row) >= 2 for row in blk["rows"])), None)
    checks.append(("docs: a line with two pieces exists to edit", di is not None))
    if di is not None:
        rows = dtree["blocks"][di]["rows"]
        n = max(len(rw) for rw in rows)
        dtree["blocks"][di] = {"type": "table", "borders": True, "header_rows": 0, "method": "edited", "beside": [],
                               "rows": [[{"pieces": [rw[c]] if c < len(rw) else []} for c in range(n)] for rw in rows]}
        dout = editor.finish(dsess, editor.from_tree(dsess, dtree))
        checks.append(("docs: the edited copy still carries Docs' own form", bool(dout.docs) and dout.integrity_ok))
        checks.append(("docs: ...with one more table", dout.html.count("<table") == sessions["docs"][1].rendered.html.count("<table") + 1))

    # Refusals.
    def refused(mutate):
        t = editor.to_tree(sess)
        mutate(t)
        try:
            editor.from_tree(sess, t)
        except editor.EditError:
            return True
        return False

    def drop_one(t):
        for blk in t["blocks"]:
            if blk["type"] == "paragraph" and blk["rows"] and blk["rows"][0]:
                blk["rows"][0].pop()
                return

    def repeat_one(t):
        for blk in t["blocks"]:
            if blk["type"] == "paragraph" and blk["rows"] and blk["rows"][0]:
                blk["rows"][0].append(dict(blk["rows"][0][0]))
                return

    def invent_one(t):
        for blk in t["blocks"]:
            if blk["type"] == "paragraph" and blk["rows"]:
                blk["rows"][0].append({"id": 999999})
                return

    checks += [
        ("a tree that drops a piece is refused", refused(drop_one)),
        ("a tree that repeats a piece is refused", refused(repeat_one)),
        ("a tree that invents a piece is refused", refused(invent_one)),
    ]

    # The server: token, capture, preview, copy.
    published = []
    server = editor.EditorServer(lambda rendered, label: published.append((rendered, label)), lambda m: None)
    server.start()
    server.offer(sess)
    base = server.url.split("?")[0]
    token = server.url.split("t=")[1]

    def get(path):
        try:
            with urllib.request.urlopen(base.rstrip("/") + path, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, b""

    def post(path, body):
        req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    checks.append(("no token, no page", get("/")[0] == 403 and get("/api/capture")[0] == 403))
    status, page = get(f"/?t={token}")
    checks.append(("the page is served with the token", status == 200 and b"Copy again" in page))
    status, body = get(f"/api/capture?t={token}")
    served = json.loads(body)
    checks.append(("the capture arrives as a tree", status == 200 and served["blocks"] and served["session"] == sess.session_id))
    status, prev = post(f"/api/preview?t={token}", served)
    checks.append(("preview renders the tree", status == 200 and prev["ok"] and "<table" in prev["html"]))
    stale = dict(served, session="not-this-one")
    checks.append(("a stale session is refused", post(f"/api/copy?t={token}", stale)[0] == 409))
    status, res = post(f"/api/copy?t={token}", served)
    checks.append(("copy again reaches the pasteboard hand-off", status == 200 and res["ok"] and len(published) == 1 and published[0][0].html))
    server.httpd.shutdown()
    return checks


CASES = [
    ("cell typography", case_cell_typography),
    ("block wide column", case_block_wide_column),
    ("small capitals label", case_small_capitals_label),
    ("divider through a space", case_divider_through_a_space),
    ("line breaks", case_line_breaks),
    ("full width row", case_full_width_row),
    ("drag geometry", case_drag_geometry),
    ("unreported neighbours", case_unreported_neighbours),
    ("stop rows do not wrap", case_stop_rows_do_not_wrap),
    ("hanging indent wrap", case_hanging_indent_wrap),
    ("bulleted page", case_bulleted_page),
    ("grid under a rule", case_grid_under_a_rule),
    ("measured typography", case_measured_typography),
    ("side by side blocks", case_side_by_side_blocks),
    ("page border lattice", case_page_border_lattice),
    ("spreadsheet profile", case_spreadsheet_profile),
    ("message profile", case_message_profile),
    ("docs profile", case_docs_profile),
    ("inset cell edges", case_inset_cell_edges),
    ("column layout", case_column_layout),
    ("faces and scripts", case_faces_and_scripts),
    ("banded table", case_banded_table),
    ("cells hold documents", case_table_cells),
    ("centred column", case_centred_column),
    ("typewritten lines", case_typewritten_lines),
    ("ordered list", case_ordered_list),
    ("numbered heading", case_numbered_heading),
    ("nested lists", case_nested_lists),
    ("inherited formatting", case_inherited_formatting),
    ("partial boundaries", case_partial_boundaries),
    ("symbol fonts", case_symbol_font),
    ("equation scripts", case_equation),
    ("dark panel", case_dark_panel),
    ("rotated ruled table", case_rotated_table),
    ("resume tab stops", case_resume),
    ("partial selection", case_partial_selection),
    ("graceful degradation", case_degradation),
    ("unknown glyphs", case_unknown_glyphs),
    ("stop geometry", case_stop_geometry),
    ("drawn boxes", case_drawn_boxes),
    ("merged row dividers", case_merged_row_dividers),
    ("web links", case_web_links),
    ("repeated values", case_repeated_values),
    ("drawn cards", case_drawn_cards),
    ("table beside text", case_table_beside_text),
    ("level rows", case_level_rows),
    ("fix-it editor", case_fix_it_editor),
    ("corpus invariant", case_corpus),
]


def main() -> int:
    failed = 0
    for name, run in CASES:
        try:
            checks = run()
        except Exception as exc:  # a crash is itself a failure
            print(f"✗ {name}: raised {exc!r}")
            failed += 1
            continue
        bad = [d for d, ok in checks if not ok]
        mark = "✓" if not bad else "✗"
        print(f"{mark} {name}  ({len(checks) - len(bad)}/{len(checks)})")
        for description, ok in checks:
            if not ok:
                print(f"    FAILED: {description}")
        failed += len(bad)
    print()
    print("all checks passed" if not failed else f"{failed} check(s) failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
