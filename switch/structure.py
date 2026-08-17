"""Deterministic structure recovery from geometry.

A PDF stores glyphs at coordinates and nothing else (C4). Paragraphs, headings,
lists and tables have to be re-derived from where things sit on the page.

Two of those inferences are safe and two are not. Line breaks caused by page
width can be identified reliably, because a wrapped line is one that reaches the
right margin. Emphasis is carried by the font resource. But a table cannot be
told apart from a multi-column layout by geometry alone (C5): both are short text
in aligned columns. That case is escalated rather than guessed, and the bias is
always towards emitting the flat result (SR-3, FR-17).
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from .model import SCRIPT_MAX_SIZE_RATIO, Line, Run

# ---------------------------------------------------------------------------
# Block types
# ---------------------------------------------------------------------------


# `SCRIPT_MAX_SIZE_RATIO` is in `model.py`: the producer's own superscript flag
# is tested against it too, in `evidence._reject_false_scripts`.
# How far past the text it rides on a script may begin, in ems of its own size.
# Usually it is tucked *inside* it: a subscript on "x" starts a fraction of a
# point before the "x" ends, which is why "set apart to the right" never
# recognised one.
SCRIPT_MAX_GAP_EMS = 0.6
# How far a script may hang below the foot of the line it rides on, as a share
# of its own height. A subscript is lowered by a fraction of its size and stays
# largely inside; a whole line of text set below another hangs much further.
# Measured: the deepest formula fragment that must keep riding hangs 15%, the
# small-capitals label that must stop hangs 42%. See `_rides_in_band`.
SCRIPT_MAX_HANG = 0.33
# A gap has to be too wide to be word spacing before it means a tab stop. Same
# threshold `evidence._split_wide_gaps` uses to break a baseline into pieces in
# the first place, so the two readings of one gap cannot disagree.
TAB_STOP_MIN_EMS = 2.5
TAB_STOP_MIN_GAP = 12.0


def same_visual_line(prev: Line, line: Line) -> bool:
    """Whether `line` is a further piece of the line `prev` sits on.

    Two things, and only two: the boxes share a vertical band, and the second
    advances to the right. Requiring a clear point of white between them looks
    equivalent and is not -- an equation's glyphs abut, and one that overlapped
    its neighbour by 0.16pt was read as beginning a line, which made a lone
    multiplication sign into a bullet and the rest of the formula into a list.
    There was no beginning of a line: there was text immediately to its left.
    """
    overlap = min(prev.bbox[3], line.bbox[3]) - max(prev.bbox[1], line.bbox[1])
    shorter = min(prev.bbox[3] - prev.bbox[1], line.bbox[3] - line.bbox[1])
    return shorter > 0 and overlap > 0.5 * shorter and line.bbox[0] > prev.bbox[0]


def set_apart(prev: Line, line: Line) -> bool:
    """Whether `line` is a piece of `prev`'s line set out to a tab stop.

    Sharing a baseline is not enough. An equation writes every glyph as its own
    positioned line, so consecutive pieces share a baseline a point and a half
    apart -- and a tab between two adjacent glyphs is not a tab stop, it is an
    invention. The gap must be too wide to be word spacing before it can mean
    the author arranged the line to a stop.
    """
    em = max(prev.size, line.size, 1.0)
    gap = line.bbox[0] - prev.bbox[2]
    return gap > max(em * TAB_STOP_MIN_EMS, TAB_STOP_MIN_GAP)


def script_beside(prev: Line, line: Line) -> str:
    """Whether `line` is a script riding on `prev`, and which kind.

    "x" and its subscript "1" are two lines to MuPDF, and must be: they have
    different baselines, which is the entire point of a subscript, and different
    sizes, which is how one is drawn. Read as two lines they become two
    paragraphs in two typefaces, and an equation is shredded into one fragment
    per glyph -- the geometric mean arrived as "x 1 x 2 x 3 ...... x n", which
    is not a layout error but a change to what the document says.

    Recognised by the three things true of every script and of nothing else: it
    is set smaller, it lies inside the vertical band of the text beside it, and
    it is set tight against that text rather than out to the right of it. The
    kind follows from which way it is displaced.

    Returns "sub", "super", or "".
    """
    if not prev.runs or not line.runs:
        return ""
    # A script rides on text. An empty paragraph mark -- a lone space, set at
    # the mark's own larger size -- is not text to ride on: the I-20's 8pt
    # "CONTINUED ATTENDANCE" beside a 10pt space arrived as a superscript.
    if not prev.text.strip() or not line.text.strip():
        return ""
    if line.size > prev.size * SCRIPT_MAX_SIZE_RATIO:
        return ""
    overlap = min(prev.bbox[3], line.bbox[3]) - max(prev.bbox[1], line.bbox[1])
    shorter = min(prev.bbox[3] - prev.bbox[1], line.bbox[3] - line.bbox[1])
    if shorter <= 0 or overlap <= 0.5 * shorter:
        return ""
    # Beside the text, not beneath it and not out at a tab stop.
    if not (
        prev.bbox[0]
        < line.bbox[0]
        <= prev.bbox[2] + max(line.size, 1.0) * SCRIPT_MAX_GAP_EMS
    ):
        return ""
    return "sub" if line.mid_y > prev.mid_y else "super"


def mark_scripts(lines: list[Line]) -> None:
    """Record, on the runs themselves, which lines are scripts of the line before.

    The same shape as `evidence.mark_underlines`: an attribute the file does not
    carry, read back off the geometry once, so everything downstream can simply
    ask the run.
    """
    for prev, line in zip(lines, lines[1:]):
        kind = script_beside(prev, line)
        if not kind:
            continue
        for run in line.runs:
            if kind == "sub":
                run.subscript = True
            else:
                run.superscript = True


def line_separator(prev: Line, line: Line) -> str:
    """What belongs between two consecutive lines of one paragraph.

    A PDF line rarely ends with a space -- the gap was the end of the line, not a
    glyph -- so naive concatenation fuses the last word of one line to the first
    of the next. A trailing hyphen is left alone rather than stitched, because
    deciding whether it was a soft break or part of a compound word cannot be
    done reliably, and inventing a word is worse than keeping a visible hyphen.

    Pieces sharing a baseline but set apart horizontally are one visual line
    arranged to a tab stop -- a heading with a date on the right, an employer
    with a location. They are separated by a tab, which reproduces the line and,
    being whitespace, cannot disturb the content check.

    A script takes no separator at all. "x" and its subscript "1" are one token
    of the document, and a space between them makes it two.
    """
    if script_beside(prev, line):
        return ""
    tail = prev.text
    if tail.endswith(("-", "‐", "­")) or tail[-1:].isspace() or line.text[:1].isspace():
        return ""
    if same_visual_line(prev, line) and set_apart(prev, line):
        return "\t"
    return " "


def join_lines(lines: list[Line]) -> str:
    """Concatenate lines of a paragraph, restoring the gaps between them."""
    if not lines:
        return ""
    out = lines[0].text
    for prev, line in zip(lines, lines[1:]):
        out += line_separator(prev, line) + line.text
    return out


@dataclass
class Paragraph:
    lines: list[Line]
    kind: str = "paragraph"  # paragraph | heading | listitem
    level: int = 0  # heading level, or list nesting depth
    marker: str = ""  # a literal bullet/number that is part of the text
    # True when the bullet exists only as drawn art, so the list markup must
    # supply it. Kept distinct from `marker` to avoid rendering it twice.
    drawn_marker: bool = False

    @property
    def runs(self) -> list[Run]:
        return [r for l in self.lines for r in l.runs]

    @property
    def text(self) -> str:
        return join_lines(self.lines)


@dataclass
class Table:
    # rows -> columns -> the lines occupying that cell
    cells: list[list[list[Line]]]
    header_rows: int = 0
    confidence: float = 0.0
    method: str = ""  # ruled | banded | adjudicated
    bbox: tuple[float, float, float, float] = (0, 0, 0, 0)
    # Per row, whether it is one cell spanning the grid. A row the document
    # drew no divider through is a section header, not a header plus an empty
    # cell -- and an empty cell is drawn, so the reader sees a box the page
    # does not have and the column beside it steps out of line.
    merged: list[bool] = field(default_factory=list)
    # Each column's share of the grid's width, as a percentage, where the
    # document drew the dividers that say so. Empty otherwise.
    widths: list[float] = field(default_factory=list)
    # Drawn marks on the page, so a cell holding a bulleted list recovers its
    # bullets exactly as a paragraph outside the table would.
    marks: list = field(default_factory=list)
    # The colour of a box drawn around the whole table, when the table is a
    # box's entire content (a callout: a badge beside its text, in a frame).
    # Drawn on the table's outer edges only; the box's border, not a grid.
    border: int | None = None
    # Text the page sets beside the table -- a drawn table on the left and a
    # column of prose to its right (the CXO brief's TAT table). Emitted as one
    # extra borderless cell spanning every row, because a destination cannot
    # put a paragraph next to a table any other way, and a table inside a
    # layout table's cell is a nesting Google Docs' own form does not carry.
    # `beside_x0` is where that text begins, `beside_right` where the region
    # ends; both in page points.
    beside: list[Line] = field(default_factory=list)
    beside_x0: float = 0.0
    beside_right: float = 0.0

    @property
    def runs(self) -> list[Run]:
        return [r for row in self.cells for cell in row for l in cell for r in l.runs] + [
            r for l in self.beside for r in l.runs
        ]

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.cells), default=0)

    @property
    def all_lines(self) -> list[Line]:
        # Not `lines`: `_block_top` and others duck-type on that name to tell
        # a table from a paragraph, and a table's top is its drawn edge.
        return [l for row in self.cells for cell in row for l in cell] + list(self.beside)


@dataclass
class Divider:
    """A rule drawn across the page that is not part of any grid.

    The line under a section heading is the only thing separating one section
    from the next, and dropping it runs "EDUCATION" straight into the entry
    below. It is structure the reader sees, and it carries no characters, so it
    can be reproduced without touching the content check (SR-1).
    """

    y: float
    x0: float
    x1: float

    @property
    def runs(self) -> list[Run]:
        return []


@dataclass
class BoxCell:
    """One drawn box placed on a `BoxGrid`, holding its own analysis.

    The analysis is held live rather than as a snapshot of its blocks:
    `promote` rebinds `analysis.blocks` when a verdict confirms a table, and a
    snapshot taken before adjudication would quietly discard the promotion.
    """

    bbox: tuple[float, float, float, float]  # the box as drawn
    row: int
    col: int
    rowspan: int
    colspan: int
    source: "Analysis" = None
    color: int = 0x222222

    @property
    def blocks(self) -> list:
        return self.source.blocks if self.source else []


@dataclass
class BoxGrid:
    """A band of drawn container boxes, arranged on one shared lattice.

    Boxes overlapping vertically sit beside each other, and two tables cannot
    sit beside each other in any destination -- so the band becomes one outer
    borderless grid whose cells are the boxes, exactly as two side-by-side
    checklists would be laid out by hand. Row and column boundaries come from
    the boxes' own edges; a box crossing several intervals spans them.
    """

    cells: list[BoxCell]
    rows: list[float]  # row boundaries, len = n_rows + 1
    cols: list[float]  # column boundaries, len = n_cols + 1
    bbox: tuple[float, float, float, float] = (0, 0, 0, 0)

    @property
    def runs(self) -> list[Run]:
        return [r for c in self.cells for b in c.blocks for r in b.runs]

    @property
    def lines(self) -> list[Line]:
        out: list[Line] = []
        for cell in self.cells:
            for b in cell.blocks:
                if isinstance(b, Paragraph):
                    out.extend(b.lines)
                elif isinstance(b, Table):
                    out.extend(
                        ln for row in b.cells for c in row for ln in c
                    )
                    out.extend(b.beside)
        return out


def _boundaries(edges: list[float], tol: float = 6.0) -> list[float]:
    """Cluster near-equal edges into one boundary each."""
    out: list[float] = []
    for e in sorted(edges):
        if not out or e - out[-1] > tol:
            out.append(e)
    return out


def arrange_boxes(boxed: list[tuple]) -> "BoxGrid":
    """Lay a band of (Box, Analysis) pairs onto one shared lattice."""
    rows = _boundaries([b.bbox[1] for b, _ in boxed] + [b.bbox[3] for b, _ in boxed])
    cols = _boundaries([b.bbox[0] for b, _ in boxed] + [b.bbox[2] for b, _ in boxed])

    def slot(bounds: list[float], lo: float, hi: float) -> tuple[int, int]:
        start = min(range(len(bounds)), key=lambda i: abs(bounds[i] - lo))
        end = min(range(len(bounds)), key=lambda i: abs(bounds[i] - hi))
        return start, max(end, start + 1)

    cells = []
    for box, source in boxed:
        r0, r1 = slot(rows, box.bbox[1], box.bbox[3])
        c0, c1 = slot(cols, box.bbox[0], box.bbox[2])
        cells.append(
            BoxCell(box.bbox, r0, c0, r1 - r0, c1 - c0, source, box.color)
        )
    return BoxGrid(
        cells,
        rows,
        cols,
        (cols[0], rows[0], cols[-1], rows[-1]),
    )


@dataclass
class Picture:
    """An image the document places: a logo, a photograph, a chart.

    Carries no characters, so like dividers and backdrops it is reproduced
    without ever touching the integrity check -- the cheap half of fidelity.
    """

    bbox: tuple[float, float, float, float]
    png: bytes = b""

    @property
    def runs(self) -> list[Run]:
        return []


Block = Paragraph | Table | Divider | BoxGrid | Picture


@dataclass
class Analysis:
    blocks: list[Block] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Regions geometry could not resolve, for optional adjudication.
    ambiguous: list["Candidate"] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Tuning constants. These are geometric thresholds, expressed in multiples of the
# body font size wherever possible so they survive documents at any scale.
# ---------------------------------------------------------------------------

LEADING_FACTOR = 1.75  # gap beyond this ends a paragraph
FULL_LINE_SLACK = 0.055  # fraction of column width a wrapped line may fall short
# No word may be assumed wider than this share of the column. The next-word test
# below is worked from a span's average character width, and one long run of
# capitals would otherwise let a genuinely short line claim it was full.
MAX_WORD_SHARE = 0.3
HEADING_SIZE_RATIO = 1.12
MIN_COL_GAP_FACTOR = 0.9  # column separator width, in ems
MIN_TABLE_ROWS = 2
MIN_TABLE_COLS = 2
# A cell holding this many words is prose, which means the region is a
# multi-column layout rather than a table.
PROSE_WORDS_PER_CELL = 14
# Below this share of rows spanning two or more columns, the region is a list
# rather than a grid, and is left flat without consulting anything.
MIN_MULTI_COLUMN_FRACTION = 0.5
# A model verdict must clear this to restructure content. Set high because the
# cost of a fabricated table exceeds the cost of a missed one (SR-3).
ACCEPT_CONFIDENCE = 0.90

# Symbol and Wingdings have no Unicode codepoints for their glyphs, so every
# bullet in a Word-produced document arrives as a private-use character --
# U+F0B7 from Symbol, U+F076 from Wingdings -- rather than as anything Unicode
# names. Matching the codepoints one document happens to use would fail on the
# next font; the general fact is that a private-use glyph carries no meaning of
# its own, so a lone one introducing a line is a bullet by construction.
_PUA = "\ue000-\uf8ff"
_BULLETS = "•‣▪●◦⁃∙·\\*–—" + _PUA

_MARKER = re.compile(
    r"^\s*("
    rf"[{_BULLETS}]"  # bullets, including private-use symbol fonts
    r"|\(?\d{1,3}[.)]"  # 1. 1) (1)
    r"|\(?[a-zA-Z][.)]"  # a. a) (a)
    r"|[ivxIVX]{1,5}[.)]"  # roman
    r")\s+"
)

# A cell containing a list marker and nothing else. Bullets set in their own
# column look exactly like a narrow first column of a table, so they have to be
# recognised or every bulleted list becomes a two-column grid.
_BARE_MARKER = re.compile(
    r"^\s*("
    rf"[{_BULLETS}]"
    r"|\(?\d{1,3}[.)]"
    r"|\(?[a-zA-Z][.)]"
    r"|[ivxIVX]{1,5}[.)]"
    r")\s*$"
)

# A bullet and nothing else. Deliberately narrower than `_BARE_MARKER`, because
# this one recognises a marker the *application* failed to report, which the list
# markup then has to supply from nothing. Only glyphs carrying no information of
# their own qualify: a "3." redrawn as a bullet would renumber the document, and
# a stray dash promoted to one would invent a list.
BULLET_GLYPH = re.compile(rf"^[•‣▪●◦⁃∙{_PUA}]$")

# A marker that enumerates nothing, so the list markup may draw its own without
# changing what the document says.
_BULLET_ONLY = re.compile(rf"^[{_BULLETS}]$")

_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def marker_kind(marker: str) -> str:
    """What an item's marker enumerates: bullet, decimal, alpha or roman.

    A bullet may be replaced by whatever bullet the destination draws, because it
    says nothing beyond "this is an item". A number may not: turning "3." into a
    bullet renumbers the document, and a reader has no way to see that it
    happened. The two therefore need different list markup, and telling them
    apart is what this decides.
    """
    text = marker.strip().strip("()").rstrip(".)")
    if _BULLET_ONLY.match(marker.strip()):
        return "bullet"
    if text.isdigit():
        return "decimal"
    if len(text) > 1 and all(c.lower() in _ROMAN_VALUES for c in text):
        return "roman"
    if len(text) == 1 and text.isalpha():
        return "roman" if text.lower() in ("i", "v", "x") else "alpha"
    return "bullet"


def marker_value(marker: str) -> int:
    """The ordinal a marker names, so a list can resume at the right number."""
    text = marker.strip().strip("()").rstrip(".)")
    kind = marker_kind(marker)
    if kind == "decimal":
        return int(text)
    if kind == "alpha":
        return ord(text.lower()) - ord("a") + 1
    if kind == "roman":
        total = previous = 0
        for char in reversed(text.lower()):
            value = _ROMAN_VALUES.get(char, 0)
            total += -value if value < previous else value
            previous = max(previous, value)
        return total or 1
    return 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def body_size(lines: list[Line]) -> float:
    """The modal point size, weighted by how much text is set in it."""
    tally: dict[float, int] = {}
    for l in lines:
        for r in l.runs:
            if r.text.strip():
                tally[round(r.size, 1)] = tally.get(round(r.size, 1), 0) + len(r.text)
    if not tally:
        return 11.0
    return max(tally.items(), key=lambda kv: kv[1])[0]


def _intervals(line: Line, merge_gap: float = 2.0) -> list[tuple[float, float]]:
    """Horizontal extents actually covered by text on a line."""
    spans = sorted(
        (r.x0, r.x1) for r in line.runs if r.text.strip()
    )
    if not spans:
        return []
    out = [list(spans[0])]
    for a, b in spans[1:]:
        if a - out[-1][1] <= merge_gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [tuple(s) for s in out]


def _rides_in_band(ref: Line, l: Line) -> bool:
    """Whether a smaller line lies inside the vertical band of the row's first.

    Rows are banded on where a line's box *starts*, which is the right measure
    while every line on the row is set in the same size. A subscript is not: it
    is smaller and lowered, so its box starts half its own size further down and
    it lands in the row beneath. The formula sheet's "x1 x2 x3" arrived with
    every base on one row and every subscript on the next.

    Being smaller is required, or two consecutive lines of body text -- whose
    boxes always overlap a little -- would collapse into one row.

    But `Line.size` is the size most of a line's *characters* are set in, and a
    line set in small capitals reports the small-cap size while its own capitals
    stand at full height. The STAT 310 syllabus's "CLASS MEETING TIME:" measures
    8.7 against 10.9 body text, so it read as smaller than the other column's
    wrapped line and was pulled into its row: the paste said "CLASS MEETING
    TIME: exam days or university holidays:", which is not a layout error but a
    change to what the document says.

    Two things together disqualify it, because either alone is wrong. A formula
    fragment routinely holds a character larger than its neighbour (a tall
    bracket beside a digit), and routinely dips below it. What no script does is
    both at once: hold a character as large as the line it supposedly rides on
    *and* hang below that line's foot. None of 201 riders sampled across the
    corpus does, the syllabus label does, and every fragment of the two maths
    documents keeps riding.
    """
    if l.size >= ref.size:
        return False
    biggest = max((r.size for r in l.runs if r.text.strip()), default=0.0)
    hangs = max(0.0, l.bbox[3] - ref.bbox[3]) / max(l.bbox[3] - l.bbox[1], 1e-6)
    if biggest >= ref.size and hangs > SCRIPT_MAX_HANG:
        return False
    overlap = min(ref.bbox[3], l.bbox[3]) - max(ref.bbox[1], l.bbox[1])
    return overlap > 0.5 * (l.bbox[3] - l.bbox[1])


def cluster_rows(lines: list[Line], tol_factor: float = 0.5) -> list[list[Line]]:
    """Group lines that share a baseline band into rows."""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda l: (l.bbox[1], l.bbox[0]))
    rows: list[list[Line]] = [[ordered[0]]]
    for l in ordered[1:]:
        ref = rows[-1][0]
        tol = max(2.0, ref.size * tol_factor)
        if abs(l.bbox[1] - ref.bbox[1]) <= tol or _rides_in_band(ref, l):
            rows[-1].append(l)
        else:
            rows.append([l])
    for r in rows:
        r.sort(key=lambda l: l.bbox[0])
    return rows


# ---------------------------------------------------------------------------
# Reading order
#
# Text is stored in the order the producing program happened to emit it, which
# for many documents is not the order a human reads it -- a heading is routinely
# stored after the body it introduces. Order must therefore come from layout
# (FR-14).
# ---------------------------------------------------------------------------

MIN_COLUMN_LINES = 4
COLUMN_HEIGHT_COVERAGE = 0.8


def _layout_columns(lines: list[Line], base: float) -> list[float] | None:
    """Detect a true multi-column page layout, if there is one.

    This is deliberately narrow. It fires only when a vertical corridor runs the
    full height of the selection, both sides hold several lines, and those lines
    are prose rather than short entries -- the combination that distinguishes a
    newspaper-style layout from a table (FR-16).
    """
    if len(lines) < MIN_COLUMN_LINES * 2:
        return None
    top = min(l.bbox[1] for l in lines)
    bottom = max(l.bbox[3] for l in lines)
    height = bottom - top
    if height <= 0:
        return None

    covered: list[tuple[float, float]] = []
    for l in lines:
        covered.extend(_intervals(l))
    if not covered:
        return None
    covered.sort()
    merged = [list(covered[0])]
    for a, b in covered[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    min_gap = max(base * 1.2, 10.0)
    boundaries = []
    for i in range(len(merged) - 1):
        if merged[i + 1][0] - merged[i][1] < min_gap:
            continue
        cut = (merged[i][1] + merged[i + 1][0]) / 2.0
        left = [l for l in lines if l.bbox[2] <= cut]
        right = [l for l in lines if l.bbox[0] >= cut]
        if len(left) < MIN_COLUMN_LINES or len(right) < MIN_COLUMN_LINES:
            continue
        # Both sides must run most of the height, or this is a table row band.
        for side in (left, right):
            span = max(l.bbox[3] for l in side) - min(l.bbox[1] for l in side)
            if span < height * COLUMN_HEIGHT_COVERAGE:
                break
        else:
            # Prose, not short table entries.
            if statistics.median(
                [len(l.text.split()) for l in left + right]
            ) >= 5:
                boundaries.append(cut)
    return boundaries or None


# A corridor separating two blocks set side by side. Both signatures have to
# agree before anything is reordered, because reordering is the one thing that
# can move a line away from the line it belongs with.
#
# A count, not a share of the region, and that is measured rather than assumed.
# Requiring each side to be a quarter of what it splits is the obvious
# "proportional" form and it is wrong: two columns need not be similar in size.
# The remittance stub's payee block is 7 lines against 29 of amounts -- 21.6% --
# and its split is the one this whole mechanism exists to make. The false splits
# it would have stopped sit at 5.3% and 6.2%, but a mark scheme's genuine-looking
# false one sits at 16.7% and the stub has a correct cut at 14.3%, so the good
# and the bad overlap and no share separates them. See the handoff.
SIDE_BY_SIDE_MIN_LINES = 4
SIDE_BY_SIDE_MAX_COOCCURRENCE = 0.15


def _side_by_side(
    lines: list[Line], base: float, min_lines: int | None = None
) -> tuple[float, float, float] | None:
    """A corridor between two blocks, and the y-range over which it is clear.

    A corridor is a property of a *region*, not of a page. On a remittance stub
    the payee block and the amounts block are separated by 130pt of white --
    but the heading centred above them both sits squarely in that gap, and
    judged over the whole selection there is no corridor at all. Judged over the
    range of y where nothing crosses, there plainly is one.

    Without this the two blocks are read by baseline alone, so they interleave:
    the customer's name lands between "Due Date" and "Taxes", which is not a
    layout error but a change to what the document says.

    Returns (cut, y0, y1), or None. Two independent things must both hold, since
    either alone has a false positive the other catches:

      no crossing  -- over [y0, y1] no line spans the cut, so nothing ties the
                      two sides together horizontally.
      no co-occurrence -- their lines almost never share a baseline, so nothing
                      ties them together vertically either. This is what keeps a
                      resume's "Rice University ....... Houston, TX" intact: that
                      pair shares a baseline on every row, and splitting it would
                      put every date in a heap at the end.
    """
    # How many lines a side must have before a gap between them is believed to
    # be a corridor rather than a coincidence. A caller with independent
    # evidence that the two sides are separate may lower it -- the drag route
    # does, because the pointer's own path says which side was worked in, and
    # that is the evidence the count was standing in for. Every other guard
    # below is unaffected, and they are the ones that tell a second column from
    # the next cell of a table row.
    if min_lines is None:
        min_lines = SIDE_BY_SIDE_MIN_LINES
    if len(lines) < min_lines * 2:
        return None
    min_gap = max(base * 3.0, 24.0)

    # The corridor is measured inside the region, and the region is narrower
    # than the selection, so nothing about the selection's own coverage can rule
    # a cut out -- pruning on it discards the very cut this exists to find.
    # What does hold either way: a side cannot gain lines by narrowing the
    # region, so a cut without enough lines beside it here has none anywhere.
    import bisect

    rights = sorted(l.bbox[2] for l in lines)
    lefts = sorted(l.bbox[0] for l in lines)
    top = min(l.bbox[1] for l in lines)
    bottom = max(l.bbox[3] for l in lines)
    middle = (top + bottom) / 2.0

    best = None
    for cut in sorted({round(l.bbox[2], 1) for l in lines}):
        if bisect.bisect_right(rights, cut) < min_lines:
            continue
        if len(lefts) - bisect.bisect_left(lefts, cut) < min_lines:
            continue

        # One pass for the region's bounds. A line that crosses the corridor
        # bounds the region; it does not veto it.
        y0, y1 = top, bottom
        for l in lines:
            if l.bbox[0] < cut < l.bbox[2]:
                if l.bbox[3] <= middle:
                    y0 = max(y0, l.bbox[3])
                else:
                    y1 = min(y1, l.bbox[1])
        if y1 <= y0:
            continue

        inside, left, right = [], [], []
        straddled = False
        for l in lines:
            if l.bbox[1] < y0 or l.bbox[3] > y1:
                continue
            inside.append(l)
            if l.bbox[2] <= cut:
                left.append(l)
            elif l.bbox[0] >= cut:
                right.append(l)
            else:
                straddled = True
                break
        if straddled:
            continue
        if len(left) < min_lines or len(right) < min_lines:
            continue
        gap = min(l.bbox[0] for l in right) - max(l.bbox[2] for l in left)
        if gap < min_gap:
            continue

        rows = cluster_rows(inside)
        shared = sum(
            1
            for r in rows
            if any(l.bbox[2] <= cut for l in r) and any(l.bbox[0] >= cut for l in r)
        )
        if rows and shared / len(rows) > SIDE_BY_SIDE_MAX_COOCCURRENCE:
            continue
        # Ranked by how much of the selection the region covers, not by how
        # wide the corridor is. Widest-gap prefers a cut placed just left of the
        # widest line on the left, since excluding that line widens the gap --
        # and excluding it is precisely the mistake, because it is the line the
        # interleaving strands.
        key = (len(inside), gap)
        if best is None or key > best[0]:
            best = (key, cut, y0, y1)
    return (best[1], best[2], best[3]) if best else None


def _ordered_blocks(lines: list[Line], base: float) -> list[Line]:
    """Reading order for one region, splitting it where two blocks sit side by side.

    One level, deliberately. Recursing into what is left above and below finds a
    corridor in every small group of lines that happens to have one, and it
    scattered the very payee block this exists to keep together. A page holding
    several side-by-side structures therefore has only its widest corridor
    honoured; the rest keep baseline order.

    Re-measured 2026-08-10, because the one-level rule reads like a hedge and
    is not. Recursing changes **no** page of 253 whole-page corpus captures --
    it never even finds a second region on one -- and a page built with two
    regions one above the other proves it does what it claims. It still cannot
    ship, and the reason is not the emitted order at all: `order_variants`
    serialises the page in this order, so reordering changes what a *reported
    selection* maps onto. The remittance stub's drag, anchored between "tear
    along" and its own last line, went from 545 characters to 362 -- the whole
    amounts column, every label from Invoice Number to Remittance Amount, fell
    outside the range and never reached the paste.

    So a second region can only be looked for after locating, on the lines a
    capture already holds, never in the order the page is matched against.
    Nothing about that is expensive; it is simply a different place to stand.
    """
    if not lines:
        return []
    region = _side_by_side(lines, base)
    if region is None:
        return [l for row in cluster_rows(lines) for l in row]

    cut, y0, y1 = region
    # Only the region is reordered. What sits above or below it -- the heading
    # the two blocks share -- keeps its place.
    above = [l for l in lines if l.bbox[3] <= y0]
    below = [l for l in lines if l.bbox[1] >= y1]
    # By identity: two lines with equal geometry and text are still two lines,
    # and `in` on a dataclass compares by value.
    placed = {id(l) for l in above} | {id(l) for l in below}
    inside = [l for l in lines if id(l) not in placed]

    out = [l for row in cluster_rows(above) for l in row]
    for side in (
        [l for l in inside if l.bbox[2] <= cut],
        [l for l in inside if l.bbox[0] >= cut],
    ):
        out.extend(l for row in cluster_rows(side) for l in row)
    out.extend(l for row in cluster_rows(below) for l in row)
    return out


def reading_order(lines: list[Line], base: float | None = None) -> list[Line]:
    """Sort lines the way a person reads them."""
    if not lines:
        return []
    if base is None:
        base = body_size(lines)

    cuts = _layout_columns(lines, base)
    if not cuts:
        return _ordered_blocks(lines, base)

    def column_of(l: Line) -> int:
        mid = (l.bbox[0] + l.bbox[2]) / 2.0
        return sum(1 for c in cuts if mid > c)

    out: list[Line] = []
    for ci in range(len(cuts) + 1):
        group = [l for l in lines if column_of(l) == ci]
        out.extend(l for row in cluster_rows(group) for l in row)
    return out


# ---------------------------------------------------------------------------
# Paragraph assembly and reflow
# ---------------------------------------------------------------------------


def _starts_list(line: Line) -> str:
    m = _MARKER.match(line.text)
    return m.group(1) if m else ""


# Two left edges closer than this are the same level. A printer's arithmetic is
# not exact and neither is a word processor's -- but a real level shift is a tab,
# an order of magnitude larger.
LIST_INDENT_TOLERANCE = 3.0

# Nothing legitimate nests further than this. A cap turns a runaway into a flat
# list, which loses shape; without one it invents a structure nobody wrote.
MAX_LIST_DEPTH = 8


def depth_key(line) -> int:
    """A key for one line that survives slicing.

    The capture's `Line` objects are rebuilt from sliced runs, so they are not
    the page's objects and their left edge moves when a drag cuts into them --
    which is exactly the case that needs the page's answer. The top of the line
    does not move.
    """
    return round(line.bbox[1] * 10)


def assign_list_depth(
    blocks,
    page_depths: dict[int, int] | None = None,
    seed: list[float] | tuple[float, ...] = (),
) -> list[float]:
    """Give every list item its nesting depth, from where its marker starts.

    An item is one level deeper than the **nearest item above it with a smaller
    left edge**. That is the whole rule, and it needs no repetition to work: a
    lone item at depth 4 still has four ancestors above it, and those ancestors
    are the evidence. An earlier draft required a level to be used more than once
    -- the test that separates a real column from noise in a table -- which is
    the wrong question here and would have flattened any only child.

    Two things are deliberately not read:

    * **A wrapped line's own left edge.** A continuation hangs further in than
      the marker it belongs to (126 for the item, 144 for its second line on the
      constitution's page 5), so only `lines[0]` is ever measured.
    * **Anything without a marker.** Indented text with no marker is a paragraph
      and keeps its indent by other means. Depth is a property of list items, so
      a document that merely indents oddly cannot manufacture one.

    `page_depths` is the same measurement taken over the **whole page** and is
    believed outright where it has an answer (`_page_list_depths`). A drag starts
    where the reader wants it, not where the outline starts, so the `5.` that
    owns a dragged `a.` is routinely outside the capture, and computing depth
    from the capture alone puts its children at the top level. Same doctrine as
    `unreported_markers`: whether an ancestor was selected must not decide how
    deep its child is. Nothing from outside the selection is emitted -- the
    ancestors are read for their positions and discarded.

    `seed` is the ancestor stack left open at the end of the *previous page*. A
    list does not stop at a page break: the constitution's `e.` is the first line
    of page 6 and its `7.`-level parent is the last thing on page 5, so measured
    within its own page it is the shallowest item there and lands at depth 0 --
    it pasted flush left while its own siblings `c.` and `d.` sat indented.

    Returns the ancestor stack as it stands after the last item, which is what
    the next page needs as its seed.
    """
    stack: list[float] = [x for x in seed]
    previous = None
    for block in blocks:
        if getattr(block, "kind", "") != "listitem" or not block.lines:
            continue
        left = block.lines[0].bbox[0]

        if page_depths is not None:
            known = page_depths.get(depth_key(block.lines[0]))
            if known is not None:
                block.level = known
                del stack[known:]
                stack.extend([left] * (known + 1 - len(stack)))
                previous = block
                continue

        # A marker that continues the one above it is at that one's level,
        # whatever the arithmetic says. "a, b, c" cannot be a change of depth;
        # a sequence that *restarts* is the signal that something changed.
        if previous is not None and _continues(previous, block):
            block.level = previous.level
            del stack[block.level + 1 :]
            stack[block.level] = left
            previous = block
            continue

        while stack and stack[-1] >= left - LIST_INDENT_TOLERANCE:
            stack.pop()
        block.level = min(len(stack), MAX_LIST_DEPTH)
        del stack[block.level :]
        stack.append(left)
        previous = block
    return stack


def _continues(previous, block) -> bool:
    """Whether `block`'s marker is the next one after `previous`'s."""
    if previous.drawn_marker or block.drawn_marker:
        return False
    kind = marker_kind(previous.marker)
    if kind != marker_kind(block.marker) or kind == "bullet":
        return False
    return marker_value(block.marker) == marker_value(previous.marker) + 1


def marker_length(text: str) -> int:
    """Length of a leading list marker and the space after it, or 0."""
    m = _MARKER.match(text)
    return len(m.group(0)) if m else 0


def starts_bold_label(line: Line) -> bool:
    """Whether a line opens with a bold label ending in a colon.

    "Languages:", "Data & Tools:" -- a labelled entry, and the convention that
    marks one. Such a line begins a new entry even when the line above it ran to
    the right margin and therefore looks like it wrapped.
    """
    real = [r for r in line.runs if r.text.strip()]
    if not real or not real[0].bold:
        return False
    prefix = ""
    for run in real:
        if not run.bold:
            break
        prefix += run.text
    return prefix.rstrip().endswith(":") and len(prefix) <= 48


# How far to the left of the text a drawn bullet may sit, in ems.
MARK_GAP_EMS = 3.0


def mark_beside(line: Line, marks, base: float):
    """The drawn mark introducing this line, if there is one.

    A bullet sits just left of the text it introduces and shares its vertical
    band. Requiring both keeps decorative dots elsewhere on the page from being
    read as list markers.
    """
    if not marks:
        return None
    box = line.bbox
    height = max(1.0, box[3] - box[1])
    for mark in marks:
        if not (box[1] - height * 0.4 <= mark.y <= box[3] + height * 0.4):
            continue
        gap = box[0] - mark.x1
        if -1.0 <= gap <= max(base * MARK_GAP_EMS, 12.0):
            return mark
    return None


def _dominant_family(line: Line) -> str:
    """The face most of a line's characters are set in."""
    tally: dict[str, int] = {}
    for r in line.runs:
        if r.text.strip():
            tally[r.family] = tally.get(r.family, 0) + len(r.text)
    return max(tally.items(), key=lambda kv: kv[1])[0] if tally else ""


def _style_of(line: Line) -> tuple:
    """A line's typographic identity, for deciding whether it continues another.

    Judged on the whole line, not on its first run. A wrapped line routinely
    begins in the middle of an emphasised phrase -- "...through **root cause /
    analysis** and shrinking..." -- and reading the line's typeface off that one
    word split the sentence across two paragraphs.
    """
    real = [r for r in line.runs if r.text.strip()]
    if not real:
        return ()
    return (round(line.size, 1), all(r.bold for r in real), _dominant_family(line))


def _first_word_width(line: Line) -> float:
    """Roughly how much room the line's first word needed.

    Estimated from the run the word starts in: MuPDF gives a span's box, not a
    character's, and `rawdict` costs 200ms on a dense page to answer a question
    this coarse.

    One character of slack, because the average advance is taken over the whole
    run -- and a word is set in letters, while the run's average is pulled down
    by the spaces, commas and full stops between them. Erring long merges two
    paragraphs that should have parted; erring short leaves the split this
    exists to close. The corpus is the arbiter, and one character is what
    `tests/render.py` and the suite agree on.
    """
    for run in line.runs:
        words = run.text.strip().split()
        if not words or not run.text:
            continue
        advance = (run.bbox[2] - run.bbox[0]) / max(len(run.text), 1)
        return advance * (len(words[0]) + 1)
    return 0.0


def _typewritten(line: Line) -> bool:
    """Whether this line is set in a face where every character is one width.

    Such a line is *placed*, not flowed: its content is aligned by padding it
    with spaces, so where it ends is a fact about the text rather than about
    the column it sits in. The I-20's amounts are set that way -- "$     67,497"
    and "$     24,065" are the same six digits in Courier and so end on exactly
    the same point, 290.0, which is also the widest anything in that column
    reaches. Each therefore read as a line the page had broken and swallowed the
    one below it, and four amounts pasted as "$ 67,497 $ 24,065 $".

    No margin measured off the column can see this: the column *is* flush,
    because every entry in it was set flush. What separates the case is the
    face, and the same doctrine already governs the message profile -- inside a
    fixed-width block the page's own line breaks are the truth.
    """
    real = [r for r in line.runs if r.text.strip()]
    return bool(real) and all(r.mono for r in real)


def _continues_at(current: list[Line]) -> float:
    """Where a wrapped line of this block has to begin.

    The block's own left edge -- *except* that a marker hangs to the left of the
    text it introduces, and the wrapped lines of that item align under the text,
    not under the marker. That is what a hanging indent is.

    Measured against the marker instead, the constitution's `8.a.iv` broke: its
    "iv." sits at 150.85 and its text at 180.00, so the second line of the item
    -- "for merchandise distribution.", at 180.00 like the first -- was 29.15pt
    from the block's leftmost edge against a tolerance of 28.5, and arrived as a
    paragraph of its own, a blank line below its own sentence and indented
    differently. A hair over, and the hair was the width of the marker.

    Only a piece that is *nothing but* a marker is skipped. Where the extractor
    hands back "a. Manage design..." as one piece there is no hanging edge to
    find and the block's own left edge is the answer, unchanged.
    """
    text = [l for l in current if not _BARE_MARKER.match(l.text.strip())]
    return min(l.bbox[0] for l in (text or current))


# White beyond a block's own line pitch that reads as a blank line: more than
# half the type size of extra white between two lines.
BLANK_LINE_EMS = 0.6


def _usual_gap(lines: list[Line]) -> float | None:
    """The median white between consecutive lines that follow one another."""
    # Boxes of consecutive lines routinely overlap by a point or two (ascent
    # meets descent), so the usual gap is often negative; it is still the
    # pitch, and it is what a blank line is measured from.
    # Only pairs where the second line is *below* the first: two pieces of one
    # visual line (a bullet and its text) are not a gap.
    gaps = sorted(
        b.bbox[1] - a.bbox[3]
        for a, b in zip(lines, lines[1:])
        if b.bbox[1] > (a.bbox[1] + a.bbox[3]) / 2.0
        and b.bbox[1] - a.bbox[3] < 3.0 * max(a.size, b.size, 1.0)
    )
    if not gaps:
        return None
    return gaps[len(gaps) // 2]


def build_paragraphs(
    lines: list[Line], base: float, marks=None, right: float | None = None
) -> list[Paragraph]:
    """Merge visual lines into paragraphs, removing page-width line breaks.

    A line that reaches the right margin was broken by the page, not by the
    author, so the following line continues it. A line that stops short ends the
    paragraph. That single test does most of the work; the rest guards against
    merging across a style change, a list item, or a vertical gap.

    `right` is where the column these lines are set in actually ends, when the
    caller knows. Read off the lines alone, the margin is wherever the longest
    of them happens to reach -- so the longest one is flush with it by
    construction and always reads as wrapped. Six press conferences listed one
    per line in a table cell had the longest two fused into "Small Luxury Hotels
    of the World Meliá Hotels International", one brand where the page has two.
    A table column wraps every one of its cells at the same edge, so the column
    knows what no single cell can.
    """
    if not lines:
        return []

    mark_scripts(lines)

    right_margin = max(l.bbox[2] for l in lines)
    if right is not None:
        right_margin = max(right_margin, right)
    left_margin = min(l.bbox[0] for l in lines)
    width = max(1.0, right_margin - left_margin)
    # A block has a right margin only where its lines actually stack against
    # one. Six press conferences listed one per line have a longest line, not a
    # margin -- nothing there was broken by the page -- and measuring how much
    # room the next word needed says nothing about a break the author made.
    # Same test as `_one_off` and `_stop_grid`: a family of one is not evidence.
    wrapped = (
        sum(1 for l in lines if l.bbox[2] >= right_margin - width * FULL_LINE_SLACK)
        > 1
    )

    paragraphs: list[Paragraph] = []
    current: list[Line] = [lines[0]]
    # Whether the line being built already runs to a tab stop.
    tabbed = False
    # The block's usual white between consecutive lines. A blank line is white
    # beyond that, whatever the face: the I-20's 8pt paragraphs sit 1pt apart
    # inside and 10pt apart between, which `LEADING_FACTOR` (an absolute
    # multiple of the size) does not see, while double-spaced prose has 10pt
    # everywhere and must not be cut into lines.
    pitch = _usual_gap(lines)

    for prev, line in zip(lines, lines[1:]):
        gap = line.bbox[1] - prev.bbox[3]
        leading = max(prev.size, line.size)
        own = _usual_gap(current) if len(current) > 1 else pitch
        # Beyond the block's own pitch *and* at least half a line of white in
        # its own right: a solution set whose display formulae push line boxes
        # apart has a negative pitch and 2.6pt of white read as a blank line.
        blank_line = (
            own is not None
            and gap > own + BLANK_LINE_EMS * leading
            and gap > 0.5 * leading
        )

        # A line was broken by the page when the next word could not have fitted
        # after it -- which is the whole of what "reaches the right margin"
        # means, and the only form of it that holds at every word length. Read
        # as a fixed fraction of the column, a line ending 0.44pt inside the
        # slack was called short and a two-line sentence of the ILTM programme
        # arrived as two paragraphs with a blank line between them; the word it
        # could not fit ("seated") is 24pt wide, twice the room that was left.
        room = width * FULL_LINE_SLACK
        if wrapped:
            room = max(room, min(_first_word_width(line), width * MAX_WORD_SHARE))
        prev_full = prev.bbox[2] >= right_margin - room and not _typewritten(prev)
        marker = _starts_list(line)

        # Pieces sharing a baseline are one visual line, whatever separates them
        # and however differently they are styled -- an employer set in bold with
        # its dates in roman on the right is still a single line of the document.
        # Splitting them was what put every heading and its date on two lines.
        # A script rides on the line before it. It is smaller and sits off the
        # baseline by design, so both the tests below -- "shares a baseline" and
        # "same size and face" -- ask the wrong question of it, and answering
        # either one honestly puts every subscript of an equation on a line of
        # its own.
        if script_beside(prev, line):
            current.append(line)
            continue
        if same_visual_line(prev, line):
            current.append(line)
            # Only a piece set out to the right closes the line. A bullet in a
            # hanging indent is also a tab stop, but the text beside it is
            # ordinary prose and wraps like any other. A glyph a point and a
            # half along is not out to the right of anything.
            tabbed = set_apart(prev, line) and line.bbox[0] > left_margin + width * 0.5
            continue

        # A line holding nothing but a bullet introduces the line beside it;
        # they are one item, however wide the gap between them.
        if _BARE_MARKER.match(prev.text.strip()):
            current.append(line)
            continue

        breaks = (
            # A line arranged to a tab stop is complete in itself. Its
            # right-hand piece reaches the margin by design, so without this it
            # would read as a wrapped line and swallow whatever follows.
            tabbed
            or starts_bold_label(line)
            or gap > leading * LEADING_FACTOR
            # A wrapped continuation never sits a blank line below the line it
            # continues, whatever the next word's width says about the margin.
            or blank_line
            or _style_of(prev) != _style_of(line)
            or bool(marker)
            # A line that stops short of the right margin was ended by its
            # author, not by the page. Interior lines of a wrapped paragraph
            # always reach the margin, so this is what separates consecutive
            # list items that carry no bullet character of their own.
            or not prev_full
            # A line repeating the line above it character for character is
            # a repeated value, not its overflow. An invoice's "June 11, 2026"
            # under "June 11, 2026" (date of issue, date due) both reach the
            # column's edge because the edge is measured off them -- a family
            # of two -- and the pair fused into one wrapped paragraph. Prose
            # the page broke never repeats a whole line.
            or _repeats(prev, line)
            # A drawn bullet introduces a new item even when the text gives no sign.
            or mark_beside(line, marks, base) is not None
            # A continuation of a wrapped line begins at the paragraph's own left
            # edge. A line starting somewhere else belongs to a different block,
            # however close it happens to sit vertically.
            or abs(line.bbox[0] - _continues_at(current))
            > max(leading * 2.5, 8.0)
        )
        if breaks:
            paragraphs.append(Paragraph(lines=current))
            current = [line]
            tabbed = False
        else:
            current.append(line)
    paragraphs.append(Paragraph(lines=current))

    for p in paragraphs:
        _classify(p, base, marks)
    return paragraphs


def _repeats(a: Line, b: Line) -> bool:
    """Whether `b` says exactly what `a` says."""
    ta, tb = " ".join(a.text.split()), " ".join(b.text.split())
    return bool(ta) and ta == tb


# Longer than this and a line is prose, whatever it is set in.
HEADING_MAX_CHARS = 120


def _numbered_heading(p: Paragraph, marker: str, base: float) -> bool:
    """Whether a numbered line is a section heading rather than a list item.

    A section number is indistinguishable from a list marker by its text: "1."
    followed by a gap is both. So the list branch of `_classify` won
    unconditionally and a numbered heading could never be classified as
    anything else -- the heading test three lines below was unreachable for it.

    Pasted as a list it also stops carrying the document's own indent, because a
    list is given the destination's. The STAT 310 syllabus sets its section
    numbers at exactly the left edge of its body text -- both at 72.00pt -- and
    "1. COURSE DESCRIPTION" arrived about a quarter-inch right of the paragraph
    beneath it.

    The evidence is the type, and **both halves of the line have to carry it**:
    the number *and* the words beside it set larger than the page's own body
    size. Measured over 3,497 corpus pages, the weaker forms are wrong:

      "the number is larger"      -- 84 pages, and nearly all of them ordinary
                                     bullets, which are routinely drawn a size
                                     or two up from the text they introduce.
      "a list of one is not one"  -- 151 pages, every one a real exam question
                                     part that happens to sit alone on its page.

    Requiring the words too is what drops a maths item like "(b) Find the
    greatest value of N such that SUM", whose oversized glyph is an operator
    beside a body-sized "(b)". What is left is 53 lines on 29 pages, every one
    of them a numbered section heading.

    Bullets are excluded outright. A bullet enumerates nothing, so nothing is
    recoverable by promoting one, and no heading carries one.
    """
    if marker_kind(marker) == "bullet":
        return False
    if len(p.text.strip()) > HEADING_MAX_CHARS:
        return False
    runs = [r for l in p.lines for r in l.runs if r.text.strip()]
    if len(runs) < 2:
        return False
    threshold = base * HEADING_SIZE_RATIO
    return runs[0].size >= threshold and max(r.size for r in runs[1:]) >= threshold


def _classify(p: Paragraph, base: float, marks=None) -> None:
    """Label a paragraph as heading, list item or body."""
    # Tested against the paragraph's joined text, not its first line: a bullet
    # set in its own column arrives as a line containing only the bullet, and
    # only once joined with the text beside it does it read as a list item.
    match = _MARKER.match(p.text)
    if match and not _numbered_heading(p, match.group(1), base):
        p.kind = "listitem"
        p.marker = match.group(1)
        return

    if mark_beside(p.lines[0], marks, base) is not None:
        p.kind = "listitem"
        p.drawn_marker = True
        return

    size = p.lines[0].size
    bold = all(l.all_bold for l in p.lines)
    short = len(p.text.strip()) <= HEADING_MAX_CHARS

    # Only larger type makes a heading. Bold alone does not: emphasis is already
    # carried faithfully at run level, so promoting every short bold line to a
    # heading would invent structure without adding information (SR-3).
    if size >= base * HEADING_SIZE_RATIO and short:
        ratio = size / base
        p.kind = "heading"
        p.level = 1 if ratio >= 1.8 else 2 if ratio >= 1.35 else 3
    elif bold and short and size > base * 1.02:
        p.kind = "heading"
        p.level = 4


# ---------------------------------------------------------------------------
# Table detection
# ---------------------------------------------------------------------------


@dataclass
class Candidate:
    """A region that looks tabular, pending confirmation."""

    rows: list[list[Line]]
    columns: list[float]  # x boundaries between columns
    bbox: tuple[float, float, float, float]
    ruled: bool
    # Per row, whether the grid's own dividers are absent from it -- a section
    # header drawn across the whole width. Empty when nothing can be said.
    merged: list[bool] = field(default_factory=list)
    reason: str = ""
    # Which ink drew the grid. A stroked lattice wants cell borders in the
    # output; a banded one already carries its rows as colour, and drawing
    # borders on top of them would add a grid the document does not have.
    method: str = "ruled"
    max_words_per_cell: int = 0
    # Fraction of rows that actually put text in two or more columns. A grid has
    # a high value; a left-aligned list with one stray wide row has a low one.
    multi_column_fraction: float = 0.0


def _column_gaps(rows: list[list[Line]], base: float) -> list[float]:
    """Find x positions where every row is blank -- candidate column separators.

    Projecting all rows onto the x axis and looking for holes is what makes this
    robust: a gap that survives every row is structural, whereas a gap in any one
    row is just where the words happened to fall.
    """
    covered: list[tuple[float, float]] = []
    for row in rows:
        for line in row:
            covered.extend(_intervals(line))
    if not covered:
        return []

    covered.sort()
    merged = [list(covered[0])]
    for a, b in covered[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    min_gap = max(base * MIN_COL_GAP_FACTOR, 6.0)
    return [
        (merged[i][1] + merged[i + 1][0]) / 2.0
        for i in range(len(merged) - 1)
        if merged[i + 1][0] - merged[i][1] >= min_gap
    ]


@dataclass
class Lattice:
    """A grid the document actually draws, in whichever ink it drew it."""

    edges: list[float]  # n + 1 row boundaries bounding n rows
    left: float
    right: float
    columns: list[float]  # interior dividers, where the document drew them
    method: str  # ruled | banded
    # Per row, whether any of those drawn dividers actually crosses it. Empty
    # when the columns were not drawn at all -- corridors in a banded grid say
    # nothing about which rows are merged, and reading them as if they did would
    # merge every row of every banded table.
    divided: list[bool] = field(default_factory=list)

    @property
    def top(self) -> float:
        return self.edges[0]

    @property
    def bottom(self) -> float:
        return self.edges[-1]


# How much of the wider rule the narrower must cover before the two are read as
# boundaries of the same lattice.
LATTICE_EXTENT_OVERLAP = 0.7


def _shares_extent(a, b) -> bool:
    """Whether two rules span the same width, and so bound the same lattice."""
    overlap = min(a[2], b[2]) - max(a[1], b[1])
    width = max(a[2] - a[1], b[2] - b[1])
    return width > 0 and overlap >= width * LATTICE_EXTENT_OVERLAP


def _extent_groups(horizontals) -> list[list[tuple[float, float, float]]]:
    """Group horizontal rules that span the same width.

    Compared against the group's own widest rule rather than against the last
    one seen, and a short rule lying *inside* that extent does not end the
    group. A rule narrower than the lattice is not one of its row boundaries --
    it is an underline on a word in a cell -- and letting one end the group
    split a four-row table into two fragments at the first cell that happened to
    contain underlined text.

    But narrower-and-inside is *also* exactly what a table drawn under a wider
    section rule looks like, and which of the two it is cannot be known from
    the rule alone. Discarding it outright read a progress report's twelve row
    boundaries as twelve underlines beneath the one rule above them, because
    that rule happened to be seen first and was 45pt wider; the table paid for
    it with every row.

    So a rule inside the group's extent is *set aside*, and what decides is
    whether anything else shares its extent. Nothing does: an underline. Eleven
    others do: a grid, whatever is drawn around it. That also makes the answer
    independent of which rule the scan happened to meet first, which is what
    made the old form fragile -- one wide rule anywhere above a table defined
    the extent for everything below it.
    """
    def span(rule) -> float:
        return rule[2] - rule[1]

    groups: list[list[tuple[float, float, float]]] = [[horizontals[0]]]
    inner: list[list[tuple[float, float, float]]] = []
    for rule in horizontals[1:]:
        widest = max(groups[-1], key=span)
        if _shares_extent(widest, rule):
            groups[-1].append(rule)
        elif widest[1] - 2 <= rule[1] and rule[2] <= widest[2] + 2:
            for family in inner:
                if _shares_extent(max(family, key=span), rule):
                    family.append(rule)
                    break
            else:
                inner.append([rule])
        else:
            groups.append([rule])
    # A family of one was an underline after all. Order the rest by where they
    # start, so a grid recovered from inside another rule's extent still claims
    # its lines in the order the page reads.
    groups += [f for f in inner if len(f) > 1]
    return sorted(groups, key=lambda g: g[0][0])


# A cell has a left edge and a right edge. One vertical alone is a page border
# or a margin rule, and it runs past whatever the table is.
MIN_BRIDGING_VERTICALS = 2
# Word's default cell margin, 0.08in. Word draws each row's cell borders
# separately, and on the documents measured the column dividers begin that far
# below the row's top rule (5.3pt on a timetable, 5.9pt on a Cambridge mark
# scheme) and meet the bottom rule exactly. An edge may miss one rule by up to
# one and a half of these; a miss of 19pt or more, seen where a totals block
# sits under a table, is a different edge.
WORD_CELL_MARGIN = 5.76
BRIDGE_INSET = 1.5 * WORD_CELL_MARGIN


def _bridged(verticals, left: float, right: float, upper: float, lower: float) -> bool:
    """Whether a drawn *cell* runs the whole way from one rule to the next.

    Two verticals, not one. A single vertical spanning the gap is not evidence
    of a cell, because a cell is bounded on both sides -- and the one vertical
    that most often spans everything is the page border. On an invoice it runs
    the full height of the body, which chained the line-item grid through the
    tear-off rule and into the remittance box below it, so a heading and a
    perforation notice were read as two more rows of the table.

    Counted by distinct x: a border drawn as several collinear segments is still
    one edge.

    An edge must meet one rule and leave no stretch of the band wider than
    `BRIDGE_INSET` undrawn. Demanding both ends within 2pt made every row of a
    Word table whose dividers start a cell margin below the row rule its own
    one-row grid, and the table came out as loose lines. Allowing any
    *fraction* of the row instead fused a totals block into the table above
    it: its edges covered three quarters of the gap band in pieces 35pt apart.
    The inset is a physical quantity, and it bounds the holes too.
    """
    families: dict[float, list[tuple[float, float]]] = {}
    for x, y0, y1 in verticals:
        if left - 2 <= x <= right + 2 and y1 > upper and y0 < lower:
            families.setdefault(round(x, 1), []).append((y0, y1))
    bridging = 0
    for segments in families.values():
        # The widest stretch of the band this edge leaves undrawn, counting the
        # two ends. Pieces that reach both rules with a 35pt hole between them
        # (a totals column under a table) are two edges; an edge starting a
        # cell margin below the rule and running to the next is one.
        gaps, reached = [], upper
        for y0, y1 in sorted(segments):
            gaps.append(y0 - reached)
            reached = max(reached, y1)
        gaps.append(lower - reached)
        top = min(y0 for y0, _ in segments)
        bottom = max(y1 for _, y1 in segments)
        meets_one = top <= upper + 2 or bottom >= lower - 2
        if meets_one and max(gaps) <= BRIDGE_INSET:
            bridging += 1
    return bridging >= MIN_BRIDGING_VERTICALS


def _stroked_lattices(rules, base: float) -> list[Lattice]:
    """Grids drawn with visible rules.

    Where a group of rules is split into separate tables is decided by the
    verticals, not by how evenly the horizontals are spaced. A vertical running
    from one horizontal to the next joins them into one grid, by construction --
    that is what drawing a cell edge means. Spacing cannot answer the same
    question: a row whose cell holds a paragraph is legitimately five times the
    height of the row above it, and reading that as the end of the table dropped
    the last and largest row of every table that had one.
    """
    if not rules or len(rules.horizontal) < MIN_TABLE_ROWS + 1:
        return []

    out: list[Lattice] = []
    for group in _extent_groups(sorted(rules.horizontal)):
        if len(group) < MIN_TABLE_ROWS + 1:
            continue
        left = min(r[1] for r in group)
        right = max(r[2] for r in group)
        run = [group[0]]
        for upper, lower in zip(group, group[1:]):
            if _bridged(rules.vertical, left, right, upper[0], lower[0]):
                run.append(lower)
                continue
            out.append(_lattice_from(run, rules, base, left, right))
            run = [lower]
        out.append(_lattice_from(run, rules, base, left, right))
    return [l for l in out if l is not None and len(l.edges) >= MIN_TABLE_ROWS + 1]


def _divider_coverage(intervals, top: float, bottom: float) -> float:
    """How much of [top, bottom] a divider's collinear segments cover, summed."""
    covered = 0.0
    reached = top
    for y0, y1 in sorted(intervals):
        lo, hi = max(y0, reached, top), min(y1, bottom)
        if hi > lo:
            covered += hi - lo
            reached = hi
    return covered


def _lattice_from(run, rules, base: float, left: float, right: float):
    if len(run) < MIN_TABLE_ROWS + 1:
        return None
    top, bottom = run[0][0], run[-1][0]
    height = bottom - top
    if height <= base or right - left <= base:
        return None

    # Verticals that run the height of the lattice are its column dividers.
    # Collinear segments are summed first: a divider is interrupted wherever a
    # merged row -- a day header spanning the full width -- crosses it, so the
    # segments between headers are one divider drawn in pieces. Requiring one
    # unbroken segment lost every column of every table with a section row.
    clusters: list[tuple[float, list]] = []
    for x, y0, y1 in sorted(rules.vertical):
        if not (left - 2 <= x <= right + 2):
            continue
        for cx, intervals in clusters:
            if abs(cx - x) < max(base * 0.5, 3.0):
                intervals.append((y0, y1))
                break
        else:
            clusters.append((x, [(y0, y1)]))
    spanning = sorted(
        x
        for x, intervals in clusters
        if _divider_coverage(intervals, top, bottom) >= height * 0.7
    )
    columns: list[float] = []
    for x in spanning:
        if columns and x - columns[-1] < max(base * 0.5, 3.0):
            continue
        columns.append(x)
    inner = [x for x in columns if left + 2 < x < right - 2]

    # Which rows those dividers are absent from. `_divider_coverage` above
    # forgives the gaps so the divider survives as one column; here the same
    # gaps are read for what they are -- the document declining to divide that
    # row, which is how a section header spanning the whole grid is drawn. The
    # ILTM programme omits its divider through "MONDAY, 29 JUNE", and the row
    # arrived as the heading plus an empty cell beside it, boxed.
    kept = {round(x, 1) for x in inner}
    segments = [
        intervals
        for x, intervals in clusters
        if any(abs(x - k) < 0.2 for k in kept)
    ]
    edges = [r[0] for r in run]
    divided: list[bool] = []
    if inner:
        for upper, lower in zip(edges, edges[1:]):
            mid = (upper + lower) / 2.0
            divided.append(
                any(y0 <= mid <= y1 for iv in segments for y0, y1 in iv)
            )
    return Lattice(
        edges=edges,
        left=left,
        right=right,
        columns=inner,
        method="ruled",
        divided=divided,
    )


def _lattice_candidate(
    lines: list[Line], lat: Lattice, base: float, taken: set[int]
) -> Candidate | None:
    """Fit a drawn grid to the lines that fall inside it."""
    rows: list[list[Line]] = []
    # Per row kept, whether the document drew no divider through it.
    merged: list[bool] = []
    # Each line belongs to exactly one row, and to exactly one lattice. The
    # bands are tested with a tolerance, so a line resting on a boundary
    # satisfies both of its neighbours and would otherwise be emitted twice.
    claimed: set[int] = set()
    for band, (upper, lower) in enumerate(zip(lat.edges, lat.edges[1:])):
        occupants = []
        for l in lines:
            if id(l) in taken or id(l) in claimed:
                continue
            if not (upper - 1 <= l.mid_y < lower + 1):
                continue
            if not (lat.left - 2 <= (l.bbox[0] + l.bbox[2]) / 2.0 <= lat.right + 2):
                continue
            occupants.append(l)
            claimed.add(id(l))
        if occupants:
            # Read down, then across. Sorting a row by x alone put every bullet
            # in a multi-line cell ahead of every line of its text, so a cell
            # holding three bulleted lines arrived as three bullets followed by
            # three run-together sentences.
            rows.append([l for sub in cluster_rows(occupants) for l in sub])
            merged.append(band < len(lat.divided) and not lat.divided[band])
    if len(rows) < MIN_TABLE_ROWS:
        return None

    # Where the document drew its column dividers, they are the columns. Where it
    # drew only the rows -- which is what banding does -- the columns are the
    # whitespace corridors surviving every row. The ambiguity that normally makes
    # such corridors untrustworthy (C5: a table and a multi-column layout look
    # alike) does not arise here, because the rows are already drawn.
    columns = lat.columns
    if not columns:
        columns = _column_gaps(rows, base)
        if _marker_column(rows, columns):
            columns = columns[1:]
    if len(columns) < MIN_TABLE_COLS - 1:
        return None
    if not any(_occupied_columns(r, columns) >= MIN_TABLE_COLS for r in rows):
        return None  # nothing actually straddles a corridor, so it carries no cells

    taken.update(claimed)
    return Candidate(
        rows=rows,
        # Non-empty only where the lattice drew its own dividers, so a banded
        # grid or one whose columns came from whitespace merges nothing.
        merged=merged,
        columns=columns,
        bbox=(lat.left, lat.top, lat.right, lat.bottom),
        ruled=True,
        reason=(
            "drawn rules form a grid"
            if lat.method == "ruled"
            else "filled bands form the rows"
        ),
        method=lat.method,
        max_words_per_cell=max(
            (len(l.text.split()) for r in rows for l in r), default=0
        ),
        multi_column_fraction=1.0,
    )


def find_ruled_tables(
    lines: list[Line], rules, base: float, bands=()
) -> list[Candidate]:
    """Recover tables whose grid the document draws.

    Where a grid is actually drawn on the page, it is the structure -- not a hint
    about it. Reading the lattice directly is both more accurate than inferring
    columns from whitespace and immune to the failure that inference has on
    sparse tables, where a column of short right-aligned numbers opens corridors
    that look like several columns instead of one.

    A grid may be drawn in either of two inks. Strokes need cell edges to qualify,
    because three horizontal rules are equally likely to be three section
    dividers. Filled bands need no such confirmation: a rule separates, but a
    band *encloses*, and a stack of alternating enclosures is a set of rows by
    construction -- there is nothing else anyone bands.
    """
    lattices = _stroked_lattices(rules, base) + [
        Lattice(
            edges=list(b.edges),
            left=b.x0,
            right=b.x1,
            columns=[],
            method="banded",
        )
        for b in bands
    ]
    taken: set[int] = set()
    out: list[Candidate] = []
    for lat in lattices:
        cand = _lattice_candidate(lines, lat, base, taken)
        if cand is not None:
            out.append(cand)
    return out


def _rules_spanning(segments, lo: float, hi: float, coverage: float) -> list[float]:
    """Rule positions whose extent covers `coverage` of the span [lo, hi]."""
    need = max(1.0, hi - lo) * coverage
    return sorted(
        pos for pos, a, b in segments if min(b, hi) - max(a, lo) >= need
    )


def _row_bbox(window: list[list[Line]]) -> tuple[float, float, float, float]:
    return (
        min(l.bbox[0] for r in window for l in r),
        min(l.bbox[1] for r in window for l in r),
        max(l.bbox[2] for r in window for l in r),
        max(l.bbox[3] for r in window for l in r),
    )


def _tab_stop_layout(cand: "Candidate") -> bool:
    """Whether a region is a tab-stop layout rather than a grid.

    Two columns where the right-hand entries are short and all end flush at the
    right margin is a line arranged to a tab stop -- a heading with a date beside
    it. The emitter reproduces that directly, so asking a model about it spends
    time and money to be told what the geometry already says.
    """
    if len(cand.columns) != 1:
        return False
    edge = cand.bbox[2]
    tolerance = max(6.0, (cand.bbox[2] - cand.bbox[0]) * 0.02)
    seen = 0
    for row in cand.rows:
        right = [l for l in row if (l.bbox[0] + l.bbox[2]) / 2.0 > cand.columns[0]]
        if not right:
            continue
        seen += 1
        if max(l.bbox[2] for l in right) < edge - tolerance:
            return False
        if sum(len(l.text.split()) for l in right) > 6:
            return False
    return seen >= 1


def _marker_column(rows: list[list[Line]], boundaries: list[float]) -> bool:
    """Whether the leftmost column holds only list markers.

    Bullets typeset in a hanging indent occupy their own vertical strip with a
    clean corridor beside them, which is indistinguishable from a narrow first
    column -- except that every cell in it is a bullet.
    """
    if not boundaries:
        return False
    cut = boundaries[0]
    filled = 0
    markers = 0
    for row in rows:
        text = "".join(
            l.text for l in row if (l.bbox[0] + l.bbox[2]) / 2.0 <= cut
        ).strip()
        if not text:
            continue
        filled += 1
        if _BARE_MARKER.match(text):
            markers += 1
    return filled >= 2 and markers >= filled * 0.6


def _occupied_columns(row: list[Line], boundaries: list[float]) -> int:
    """How many distinct columns this row actually has text in."""
    seen = set()
    for line in row:
        for a, b in _intervals(line):
            mid = (a + b) / 2.0
            seen.add(sum(1 for x in boundaries if mid > x))
    return len(seen)


def find_candidates(lines: list[Line], rules, base: float) -> list[Candidate]:
    """Identify regions whose alignment is consistent with a table.

    Column boundaries come from whitespace corridors that survive every row in
    the window. Vertical rules are not used to place boundaries -- a drawn box
    such as a checkbox produces rules that are cell content rather than a
    divider -- but they do raise confidence once boundaries are known.

    A window is only a candidate if at least one of its rows genuinely spans two
    or more columns. Without that, aligned text is just a list.
    """
    rows = cluster_rows(lines)
    if len(rows) < MIN_TABLE_ROWS:
        return []

    candidates: list[Candidate] = []
    start = 0
    while start < len(rows):
        best: Candidate | None = None
        for end in range(start + MIN_TABLE_ROWS, len(rows) + 1):
            window = rows[start:end]
            cols = _column_gaps(window, base)
            if len(cols) < MIN_TABLE_COLS - 1:
                break
            if _marker_column(window, cols):
                # The bullets are not a column; what remains might still be one.
                cols = cols[1:]
                if len(cols) < MIN_TABLE_COLS - 1:
                    break
            if not any(
                _occupied_columns(r, cols) >= MIN_TABLE_COLS for r in window
            ):
                continue

            bbox = _row_bbox(window)
            v_hits = h_hits = 0
            if rules:
                verticals = _rules_spanning(rules.vertical, bbox[1], bbox[3], 0.6)
                horizontals = _rules_spanning(rules.horizontal, bbox[0], bbox[2], 0.6)
                tol = max(base * 0.6, 4.0)
                v_hits = sum(
                    1 for c in cols if any(abs(v - c) <= tol for v in verticals)
                )
                h_hits = len(horizontals)

            best = Candidate(
                rows=window,
                columns=cols,
                bbox=bbox,
                ruled=v_hits >= 1 and h_hits >= MIN_TABLE_ROWS,
                max_words_per_cell=max(
                    (len(l.text.split()) for r in window for l in r), default=0
                ),
                multi_column_fraction=sum(
                    1 for r in window if _occupied_columns(r, cols) >= MIN_TABLE_COLS
                )
                / len(window),
            )
        if best is not None:
            candidates.append(best)
            start += len(best.rows)
        else:
            start += 1
    return candidates


def _trim_edge_columns(
    grid: list[list[list[Line]]],
) -> tuple[list[list[list[Line]]], tuple[int, int]]:
    """Drop empty leading and trailing columns, and say which survived.

    The outermost rules of a lattice are its border, so the strips beyond them
    are empty by construction. Interior empty columns are left alone -- a blank
    column in a form is content, not an artefact.
    """
    if not grid:
        return grid, (0, 0)
    width = max(len(row) for row in grid)

    def blank(index: int) -> bool:
        return all(
            not "".join(
                l.text for l in (row[index] if index < len(row) else [])
            ).strip()
            for row in grid
        )

    first, last = 0, width - 1
    while first < last and blank(first):
        first += 1
    while last > first and blank(last):
        last -= 1
    return [row[first : last + 1] for row in grid], (first, last)


def _column_shares(cand: Candidate, kept: tuple[int, int]) -> list[float]:
    """Each surviving column's width, as a share of the columns that survive.

    The document drew its dividers; where they sit is the column layout, and it
    is the only statement about width anyone has. Left unsaid, a destination
    sizes the columns from the text in them -- and a narrow column of times
    beside a wide column of prose loses, so "18.00 - 19.00" arrives broken over
    three lines. Shares rather than points, because the destination decides the
    total width and the source decides only the proportions.
    """
    if not cand.columns:
        return []
    bounds = [cand.bbox[0], *cand.columns, cand.bbox[2]]
    widths = [b - a for a, b in zip(bounds, bounds[1:])]
    first, last = kept
    widths = widths[first : last + 1]
    total = sum(widths)
    if total <= 0 or any(w <= 0 for w in widths):
        return []
    return [w / total * 100.0 for w in widths]


def _assign_cells(cand: Candidate) -> list[list[list[Line]]]:
    """Place each line into the column its horizontal centre falls in."""
    bounds = cand.columns
    ncols = len(bounds) + 1
    grid: list[list[list[Line]]] = []
    for row in cand.rows:
        cells: list[list[Line]] = [[] for _ in range(ncols)]
        for line in row:
            # Split a line whose runs straddle a boundary.
            buckets: dict[int, list[Run]] = {}
            for r in line.runs:
                mid = (r.x0 + r.x1) / 2.0
                ci = sum(1 for b in bounds if mid > b)
                buckets.setdefault(ci, []).append(r)
            for ci, runs in buckets.items():
                cells[min(ci, ncols - 1)].append(Line(runs=runs, page=line.page))
        grid.append(cells)
    return grid


# A rule narrower than this share of the text's own width is an underline, a
# strike-through or a cell edge, not a separator between sections.
DIVIDER_WIDTH_FRACTION = 0.6


def _block_bbox(block: Block) -> tuple[float, float, float, float]:
    if isinstance(block, Table):
        return block.bbox
    boxes = [l.bbox for l in block.lines]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _insert_dividers(blocks: list[Block], rules) -> list[Block]:
    """Restore rules that sit in the gap between two blocks.

    Only rules falling cleanly between two blocks qualify. That is what a
    section separator is, and it excludes by construction the rules that belong
    to something else: a table's own lattice lies inside a block rather than
    between two, and a rule above or below the selection has no block on one
    side of it.
    """
    if not rules or not rules.horizontal or len(blocks) < 2:
        return blocks

    boxes = [_block_bbox(b) for b in blocks]
    span = max(1.0, max(b[2] for b in boxes) - min(b[0] for b in boxes))

    out: list[Block] = []
    used: set[int] = set()
    for position, block in enumerate(blocks):
        if position:
            above, below = boxes[position - 1], boxes[position]
            for index, (y, x0, x1) in enumerate(rules.horizontal):
                if index in used or x1 - x0 < span * DIVIDER_WIDTH_FRACTION:
                    continue
                if above[3] <= y <= below[1]:
                    used.add(index)
                    out.append(Divider(y=y, x0=x0, x1=x1))
        out.append(block)
    return out


def analyse(
    lines: list[Line],
    rules=None,
    marks=None,
    bands=(),
    page_depths: dict[int, int] | None = None,
) -> Analysis:
    """Recover structure from a selection's lines.

    Drawn tables are emitted directly, since a grid the document draws is
    positive evidence. Aligned-but-unruled regions holding short cells are
    emitted as tables only if a caller confirms them; everything else falls
    through to paragraphs.
    """
    result = Analysis()
    lines = [l for l in lines if l.runs]
    if not lines:
        return result

    base = body_size(lines)
    # Storage order is not reading order (FR-14); fix that before anything else
    # interprets adjacency as meaning.
    lines = reading_order(lines, base)

    # A drawn grid is positive evidence, so it is read directly and its lines are
    # withheld from the inference-based path entirely.
    confirmed: list[Candidate] = find_ruled_tables(lines, rules, base, bands)
    spoken_for = {id(l) for c in confirmed for r in c.rows for l in r}
    remaining = [l for l in lines if id(l) not in spoken_for]

    for c in find_candidates(remaining, rules, base):
        if c.ruled:
            c.reason = "visible rules form a grid"
            confirmed.append(c)
        elif c.max_words_per_cell > PROSE_WORDS_PER_CELL:
            # Long flowing cells mean a multi-column layout, not a table (FR-16).
            result.warnings.append(
                f"aligned region at y={c.bbox[1]:.0f} treated as layout columns, "
                f"not a table (cells hold up to {c.max_words_per_cell} words)"
            )
        elif _tab_stop_layout(c):
            result.warnings.append(
                f"aligned region at y={c.bbox[1]:.0f} is a tab stop, not a table"
            )
        elif c.multi_column_fraction < MIN_MULTI_COLUMN_FRACTION:
            # Mostly one column of text with an occasional wide row: a list that
            # happens to sit beside something, not a grid. Not worth asking about.
            result.warnings.append(
                f"aligned region at y={c.bbox[1]:.0f} left flat: only "
                f"{c.multi_column_fraction:.0%} of rows span multiple columns"
            )
        else:
            c.reason = "columns aligned but unruled"
            result.ambiguous.append(c)

    claimed = {id(l) for c in confirmed for r in c.rows for l in r}
    blocks: list[Block] = []
    buffer: list[Line] = []

    def flush():
        if buffer:
            # Whitespace-only paragraphs are spacing artefacts of the page, not
            # content; dropping them changes no character that survives folding.
            blocks.extend(
                p for p in build_paragraphs(buffer, base, marks) if p.text.strip()
            )
            buffer.clear()

    # A table is emitted at the position of its earliest line in reading order.
    order = {id(l): i for i, l in enumerate(lines)}
    table_by_first: dict[int, Candidate] = {}
    for c in confirmed:
        first = min(
            (l for r in c.rows for l in r),
            key=lambda l: order.get(id(l), len(order)),
        )
        table_by_first[id(first)] = c

    for line in lines:
        if id(line) in table_by_first:
            flush()
            c = table_by_first[id(line)]
            cells, kept = _trim_edge_columns(_assign_cells(c))
            blocks.append(
                Table(
                    cells=cells,
                    widths=_column_shares(c, kept),
                    header_rows=1 if len(c.rows) > 1 else 0,
                    confidence=0.95,
                    method=c.method,
                    bbox=c.bbox,
                    merged=list(c.merged),
                    marks=list(marks or []),
                )
            )
        elif id(line) not in claimed:
            buffer.append(line)
    flush()

    # After the blocks are in reading order and before anything renders them:
    # depth is a property of the run of list items as a whole, so it cannot be
    # decided inside `build_paragraphs`, which sees one buffer between tables.
    assign_list_depth(blocks, page_depths)

    result.blocks = _insert_dividers(blocks, rules)
    return result


def promote(
    analysis: Analysis,
    cand: Candidate,
    header_rows: int,
    confidence: float,
    marks=None,
) -> None:
    """Convert an adjudicated candidate into a real table, in place.

    Used after a structural verdict confirms an ambiguous region. The lines are
    already present as paragraphs, so the paragraphs they came from are replaced
    rather than appended.
    """
    claimed = {id(l) for r in cand.rows for l in r}
    cells, kept = _trim_edge_columns(_assign_cells(cand))
    table = Table(
        cells=cells,
        widths=_column_shares(cand, kept),
        header_rows=header_rows,
        confidence=confidence,
        method="adjudicated",
        bbox=cand.bbox,
        marks=list(marks or []),
    )
    out: list[Block] = []
    inserted = False
    for b in analysis.blocks:
        if isinstance(b, Paragraph) and any(id(l) in claimed for l in b.lines):
            keep = [l for l in b.lines if id(l) not in claimed]
            if not inserted:
                out.append(table)
                inserted = True
            if keep:
                out.append(Paragraph(lines=keep, kind=b.kind, level=b.level, marker=b.marker))
        else:
            out.append(b)
    if not inserted:
        out.append(table)
    analysis.blocks = out
