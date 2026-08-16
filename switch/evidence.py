"""The source-file evidence layer.

The original PDF is the highest-fidelity evidence available (FR-6). The system's
own PDF text layer is not usable for typography: it reports every face as
Helvetica, discarding the bold/regular distinction before any application can see
it. Reading the file directly with MuPDF recovers the true embedded font
resource, and with it emphasis.

This module extracts runs from the file and locates a user's selection within
them, so that on-screen selected text can be re-associated with its typography.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, replace

import fitz  # PyMuPDF

from .model import (
    SCRIPT_MAX_SIZE_RATIO,
    Line,
    Run,
    analyse_font,
    decode_symbol,
    fold,
    fold_with_map,
    is_symbol_font,
)


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def _per_document(page, slot: str, build):
    """Memoise a page-level parse on the *document*, not on the page.

    `doc[n]` builds a fresh `Page` every time it is subscripted, so a cache
    kept on the page object never hits across calls. Both of the page-level
    parses are made several times for one capture -- the text three times (two
    order variants, plus the scan for unreported markers) and the drawings four
    (rules, boxes, marks, fills) -- and on a dense page the text parse alone is
    260ms, which was most of the budget being spent twice over (NFR-2).

    Read-only by contract: every caller builds its own objects from the result.
    """
    owner = getattr(page, "parent", None)
    if owner is None:
        return build(page)
    cache = getattr(owner, slot, None)
    if cache is None:
        cache = {}
        try:
            setattr(owner, slot, cache)
        except Exception:
            return build(page)
    if page.number not in cache:
        cache[page.number] = build(page)
    return cache[page.number]


def extract_runs(doc: "fitz.Document", pageno: int) -> list[Run]:
    """All text runs on one page, in MuPDF's reading order.

    Geometry is normalised into displayed space. On a rotated page MuPDF reports
    text in the page's unrotated coordinates, where a line of text runs
    vertically -- every downstream notion of rows, columns and reading order
    assumes otherwise, so the rotation is applied here, once, rather than being
    special-cased everywhere after.
    """
    page = doc[pageno]
    data = _per_document(page, "_switch_text_dicts", lambda p: p.get_text("dict"))
    matrix = page.rotation_matrix if page.rotation else None
    runs: list[Run] = []
    line_no = 0

    def place(bbox) -> tuple[float, float, float, float]:
        if matrix is None:
            return tuple(bbox)
        rect = fitz.Rect(bbox) * matrix
        rect.normalize()
        return (rect.x0, rect.y0, rect.x1, rect.y1)

    for block in data.get("blocks", []):
        if block.get("type") != 0:  # image block; carries no text
            continue
        for line in block.get("lines", []):
            produced = False
            for span in line.get("spans", []):
                text = span.get("text", "")
                if not text:
                    continue
                style = analyse_font(span.get("font", ""), int(span.get("flags", 0)))
                font, family = style["name"], style["family"]
                # Symbol's private-use codepoints are the published Symbol
                # encoding, so the real character is recoverable here, where the
                # face is still known. Downstream it is not: U+F0B4 alone cannot
                # be told from the same codepoint in Wingdings, which means
                # something else. Once decoded the run no longer claims Symbol --
                # a real "x" set in Symbol renders as the empty box this exists
                # to remove, and the character now needs no particular face.
                if is_symbol_font(font, family):
                    decoded = decode_symbol(text)
                    if decoded != text:
                        text = decoded
                        if not any(0xE000 <= ord(c) <= 0xF8FF for c in text):
                            font, family = "", ""
                runs.append(
                    Run(
                        text=text,
                        page=pageno,
                        bbox=place(span["bbox"]),
                        font=font,
                        family=family,
                        size=float(span.get("size", 0.0)),
                        bold=style["bold"],
                        weight=style["weight"],
                        italic=style["italic"],
                        mono=style["mono"],
                        serif=style["serif"],
                        superscript=style["superscript"],
                        color=int(span.get("color", 0)) & 0xFFFFFF,
                        line_no=line_no,
                    )
                )
                produced = True
            if produced:
                line_no += 1
    _relative_emphasis(runs)
    _reject_false_scripts(runs)
    attach_links(runs, page_links(page), matrix)
    return runs


# A link is an annotation over an area, not a property of the characters under
# it, so which run it covers is a question about geometry. The annotation is
# drawn a shade wider than the word -- a producer pads it so the click target is
# comfortable -- and it stops at the word, so the run beside it overlaps only by
# the punctuation that follows. Judged as a share of the *run's* own width the
# two are never close: on the syllabus every covered run scores 0.95 or better
# and every neighbour 0.33 or less.
LINK_COVERAGE = 0.6

# A scheme-less target, which a "launch" action carries: "canvas.rice.edu".
_BARE_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/|$)", re.I)


def link_target(link: dict) -> str:
    """The address a PDF link annotation points at, or "" if it points nowhere.

    Only targets that mean something outside the file survive. A `GOTO` link is
    a jump to a page of *this* PDF: there is no such page at the destination, so
    reproducing it as an address would invent one. A `LAUNCH` action names a
    file, and where that file is plainly a host -- which is how a producer that
    lost the URI action writes a web address -- it is one.
    """
    kind = link.get("kind")
    if kind == fitz.LINK_URI:
        return (link.get("uri") or "").strip()
    if kind == fitz.LINK_LAUNCH:
        target = (link.get("file") or "").strip()
        if "://" in target:
            return target
        if _BARE_HOST.match(target):
            return "https://" + target
    return ""


def page_links(page) -> list[tuple[tuple[float, float, float, float], str]]:
    """Every reproducible link on a page, as (rectangle, address)."""

    def build(p):
        try:
            raw = p.get_links()
        except Exception:
            return []
        out = []
        for link in raw:
            if target := link_target(link):
                r = fitz.Rect(link["from"])
                out.append(((r.x0, r.y0, r.x1, r.y1), target))
        return out

    return _per_document(page, "_switch_links", build)


def unreproducible_links(page) -> int:
    """How many of a page's links point somewhere a paste cannot follow (SR-2)."""
    try:
        raw = page.get_links()
    except Exception:
        return 0
    return sum(1 for link in raw if not link_target(link))


def attach_links(runs: list[Run], links, matrix=None) -> None:
    """Mark each run with the address drawn over it, if any."""
    if not links:
        return
    placed = []
    for (x0, y0, x1, y1), target in links:
        if matrix is not None:
            rect = fitz.Rect(x0, y0, x1, y1) * matrix
            rect.normalize()
            x0, y0, x1, y1 = rect.x0, rect.y0, rect.x1, rect.y1
        placed.append(((x0, y0, x1, y1), target))
    for run in runs:
        width = run.x1 - run.x0
        if width <= 0:
            continue
        for (x0, y0, x1, y1), target in placed:
            if not y0 <= run.mid_y <= y1:
                continue
            overlap = min(run.x1, x1) - max(run.x0, x0)
            if overlap >= width * LINK_COVERAGE:
                run.link = target
                break


def _reject_false_scripts(runs: list[Run]) -> None:
    """Drop the producer's superscript flag from runs that are not set smaller.

    MuPDF decides the flag by comparing a span's origin against the baseline of
    the line it put the span in -- so whichever glyph it met first defines where
    the baseline is, and every span sitting elsewhere on that line is reported
    raised. Real documents are full of a glyph sitting elsewhere: an empty
    paragraph between two paragraphs is a space, set at the paragraph mark's own
    size, on its own baseline, and MuPDF groups it with the line beside it. On
    the ILTM programme three whole body lines were flagged that way -- 9.1pt
    lines, the full width of their column -- and each arrived in Google Docs
    lifted half a line above its neighbours, one of them with the empty line's
    5pt space wedged in front of it.

    A script is set smaller than the text it rides on. A run set at its own
    line's dominant size *is* that text and has nothing to ride on, whatever the
    file says about its baseline. Same test `structure.script_beside` applies to
    a script written as its own line, so the two readings cannot disagree.
    """
    dominant: dict[tuple[int, int], float] = {}
    tally: dict[tuple[int, int], dict[float, int]] = {}
    for r in runs:
        if r.text.strip():
            sizes = tally.setdefault((r.page, r.line_no), {})
            key = round(r.size, 1)
            sizes[key] = sizes.get(key, 0) + len(r.text)
    for key, sizes in tally.items():
        dominant[key] = max(sizes.items(), key=lambda kv: kv[1])[0]
    for r in runs:
        if not r.superscript:
            continue
        body = dominant.get((r.page, r.line_no))
        if body is not None and r.size > body * SCRIPT_MAX_SIZE_RATIO:
            r.superscript = False


def _relative_emphasis(runs: list[Run]) -> None:
    """Mark as bold any face heavier than its family's own text weight.

    A Singapore arrival card sets its labels in Roboto-Regular and its answers
    in Roboto-Medium. Nothing in the file says "bold" -- the descriptor bit is
    clear and the name says Medium -- yet every reader sees the answers as
    emphasised, because on that page they are the heavy face.

    Judged per family against the weight *most of its characters* are set in --
    the same rule `_style_of` uses for a line's typeface, and for the same
    reason. Against the lightest weight instead, a page whose body is Medium
    and whose one footnote is Light would arrive entirely bold; against the
    dominant one, a page set in Medium throughout is emphasised nowhere, which
    is what a reader sees.
    """
    seen: dict[str, dict[int, int]] = {}
    for r in runs:
        if r.family and r.text.strip():
            tally = seen.setdefault(r.family, {})
            tally[r.weight] = tally.get(r.weight, 0) + len(r.text)
    text_weight = {
        family: max(tally.items(), key=lambda kv: kv[1])[0]
        for family, tally in seen.items()
    }
    for r in runs:
        if not r.bold and r.weight > text_weight.get(r.family, r.weight):
            r.bold = True


# A horizontal gap wider than this many ems means the runs either side belong to
# different cells or different columns, even though they share a baseline.
WIDE_GAP_EMS = 2.5
WIDE_GAP_MIN = 12.0


def _split_wide_gaps(runs: list[Run]) -> list[list[Run]]:
    """Split a baseline's runs wherever a gap is too wide to be word spacing.

    MuPDF reports everything sharing a baseline as one line, so two facing
    columns of a footer arrive fused. Splitting on the gap recovers them as
    separate pieces of content and, as a side effect, separates table cells.
    """
    if not runs:
        return []
    groups: list[list[Run]] = [[runs[0]]]
    for prev, r in zip(runs, runs[1:]):
        em = max(prev.size, r.size, 1.0)
        gap = r.x0 - prev.x1
        if gap > max(em * WIDE_GAP_EMS, WIDE_GAP_MIN):
            groups.append([r])
        else:
            groups[-1].append(r)
    return groups


def ordered_runs(doc: "fitz.Document", pageno: int) -> list[Run]:
    """A page's runs in reading order, renumbered so lines regroup correctly.

    The application reports a selection in the order a person reads it, while the
    file stores runs in whatever order the producer emitted them -- routinely
    with a heading after the body it introduces. Matching one against the other
    requires both to be in the same order, so the file is brought into reading
    order before it is indexed.
    """
    from .structure import reading_order

    lines = reading_order(group_lines(extract_runs(doc, pageno)))
    out: list[Run] = []
    for index, line in enumerate(lines):
        for run in line.runs:
            run.line_no = index
            out.append(run)
    return out


def order_variants(doc: "fitz.Document", pageno: int) -> list[list[Run]]:
    """Several plausible orderings of a page's runs.

    An application reports its selection in whatever order it reads the page, and
    that need not be the order chosen here. Preview reads a rotated page in its
    unrotated space, which comes out column-major -- every label first, then
    every value -- while this code reads it as displayed, row by row. Neither is
    wrong, but a selection can only be located if the two agree.

    So rather than insisting on one canonical order, the likely ones are offered
    and the match decides. Which variant wins does not affect the output:
    structure is re-derived from geometry afterwards regardless of how the runs
    happened to be threaded together for matching.
    """
    runs = extract_runs(doc, pageno)
    lines = group_lines(runs)

    from .structure import reading_order

    def flatten(ordered: list[Line]) -> list[Run]:
        out: list[Run] = []
        for index, line in enumerate(ordered):
            for run in line.runs:
                # Copy: line numbers differ per variant and must not collide.
                out.append(Run(**{**run.__dict__, "line_no": index}))
        return out

    column_major = sorted(lines, key=lambda l: (round(l.bbox[0] / 4.0), l.bbox[1]))
    return [
        flatten(reading_order(lines)),
        flatten(column_major),
        flatten(lines),  # the order the file happens to store them in
    ]


class PageMatcher:
    """Locates a selection against any of a page's plausible orderings."""

    def __init__(self, variants: list[list[Run]]):
        self.indexes = [PageIndex(v) for v in variants]

    @property
    def primary(self) -> "PageIndex":
        return self.indexes[0]

    def contains(self, text: str) -> bool:
        needle = fold(text)
        return any(needle in index.folded for index in self.indexes)

    def find(self, needle: str):
        """Return (index, span) for the first ordering that contains the needle.

        Exact containment is tried across every ordering before any approximate
        match is attempted anywhere, so a good match in a later variant is never
        beaten by a loose one in an earlier variant.
        """
        folded = fold(needle)
        for index in self.indexes:
            position = index.folded.find(folded)
            if position >= 0:
                span = index.raw_span(position, position + len(folded))
                if span:
                    return index, span
        for index in self.indexes:
            span = locate(index, needle)
            if span:
                return index, span
        return None, None

    # Runs shorter than this are punctuation and separators, which appear
    # everywhere and prove nothing about what was selected.
    ANCHOR_MIN = 6
    COVERAGE_MIN = 0.5

    def find_by_content(self, needle: str):
        """Identify the selected runs by content rather than by order.

        The last resort, for when no ordering reproduces the application's own.
        A run whose text appears in the selection is part of that selection,
        whatever position either side assigns it, and the stretch from the first
        such run to the last is the region the user dragged across.

        Coarser than a positional match -- text repeated elsewhere on the page
        can widen the range -- so it runs only after exact matching has failed,
        and the caller reports that the boundaries are approximate.
        """
        need = fold(needle)
        if not need:
            return None, None
        index = self.primary

        hits = [
            position
            for position, run in enumerate(index.runs)
            if len(fold(run.text)) >= self.ANCHOR_MIN and fold(run.text) in need
        ]
        if not hits:
            return None, None
        if sum(len(fold(index.runs[i].text)) for i in hits) < len(need) * self.COVERAGE_MIN:
            return None, None

        start = sum(len(r.text) for r in index.runs[: hits[0]])
        end = sum(len(r.text) for r in index.runs[: hits[-1] + 1])
        return index, (start, end)


def group_lines(runs: list[Run]) -> list[Line]:
    """Regroup runs into visual lines, splitting lines that span a wide gap."""
    lines: list[Line] = []
    current: list[Run] = []
    current_no = None

    def emit(batch: list[Run]) -> None:
        for piece in _split_wide_gaps(batch):
            lines.append(Line(runs=piece, page=piece[0].page))

    for r in runs:
        if current_no is None or r.line_no == current_no:
            current.append(r)
            current_no = r.line_no
        else:
            emit(current)
            current = [r]
            current_no = r.line_no
    if current:
        emit(current)
    return lines


# ---------------------------------------------------------------------------
# Ruled lines
#
# A table whose cells are drawn with visible rules can be recovered from geometry
# with certainty rather than inference. Rules appear either as stroked line
# segments or as filled rectangles thin enough to read as a line.
# ---------------------------------------------------------------------------

RULE_MAX_THICKNESS = 3.0
RULE_MIN_LENGTH = 8.0


@dataclass
class Rules:
    horizontal: list[tuple[float, float, float]]  # y, x0, x1
    vertical: list[tuple[float, float, float]]  # x, y0, y1

    def __bool__(self) -> bool:
        return bool(self.horizontal or self.vertical)


def _drawings(page) -> list:
    """A page's vector paths, fetched once.

    `get_drawings()` re-parses the content stream, and rules, marks and fills are
    three readings of the same paths. Fetching it per reader tripled the cost of
    every page for no new information (NFR-2).
    """

    def build(p):
        try:
            return p.get_drawings()
        except Exception:
            return []

    return _per_document(page, "_switch_drawings", build)


def extract_rules(doc: "fitz.Document", pageno: int) -> Rules:
    """Horizontal and vertical rule segments drawn on a page."""
    page = doc[pageno]
    horizontal: list[tuple[float, float, float]] = []
    vertical: list[tuple[float, float, float]] = []

    drawings = _drawings(page)
    if not drawings:
        return Rules([], [])

    # Vector drawings are reported in the page's unrotated space while text is
    # reported as displayed. On a rotated page the two disagree -- and what is
    # vertical in one is horizontal in the other -- so rules are brought into
    # the same space as the text before being classified at all.
    matrix = page.rotation_matrix if page.rotation else None

    def add_segment(x0, y0, x1, y1):
        if matrix is not None:
            start = fitz.Point(x0, y0) * matrix
            end = fitz.Point(x1, y1) * matrix
            x0, y0, x1, y1 = start.x, start.y, end.x, end.y
        if abs(y1 - y0) <= RULE_MAX_THICKNESS and abs(x1 - x0) >= RULE_MIN_LENGTH:
            horizontal.append(((y0 + y1) / 2.0, min(x0, x1), max(x0, x1)))
        elif abs(x1 - x0) <= RULE_MAX_THICKNESS and abs(y1 - y0) >= RULE_MIN_LENGTH:
            vertical.append(((x0 + x1) / 2.0, min(y0, y1), max(y0, y1)))

    for path in drawings:
        for item in path.get("items", []):
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                add_segment(p1.x, p1.y, p2.x, p2.y)
            elif kind == "re":
                r = item[1]
                # A thin rectangle is a rule; a fat one is a cell shade or border
                # box, whose four edges are each a rule.
                if min(r.width, r.height) <= RULE_MAX_THICKNESS:
                    add_segment(r.x0, r.y0, r.x1, r.y1)
                elif path.get("type") in ("s", "fs"):
                    add_segment(r.x0, r.y0, r.x1, r.y0)
                    add_segment(r.x0, r.y1, r.x1, r.y1)
                    add_segment(r.x0, r.y0, r.x0, r.y1)
                    add_segment(r.x1, r.y0, r.x1, r.y1)

    # A rule tracing the edge of the page is a border or a background panel, not
    # part of any table, and it joins unrelated grids together if kept.
    width, height = page.rect.width, page.rect.height

    def edge(pos: float, start: float, end: float, extent: float, across: float) -> bool:
        return (pos <= 2 or pos >= extent - 2) and (end - start) >= across * 0.95

    # Each axis is merged against the other's raw segments: what closes a break
    # in a row boundary is the column divider drawn through it, and vice versa.
    return Rules(
        [
            r
            for r in _merge_collinear(horizontal, crossing=vertical)
            if not edge(r[0], r[1], r[2], height, width)
        ],
        [
            r
            for r in _merge_collinear(vertical, crossing=horizontal)
            if not edge(r[0], r[1], r[2], width, height)
        ],
    )


# A divider within this of a run's own edge separates that run from its
# neighbour; it does not pass through it.
DIVIDER_EDGE_MARGIN = 1.0


def _span_char_boxes(doc: "fitz.Document", pageno: int, clip) -> dict:
    """Per-character x extents of the spans meeting `clip`, keyed by span bbox.

    `rawdict` re-parses the page and on a dense one costs 200ms -- a fifth of
    the whole budget (NFR-2) for a question about three runs. Clipped, MuPDF
    still returns each intersecting span *whole*, so the answer is identical
    and the cost is proportional to the region that asked: 23ms instead of 218
    on a mind map, 0.8 instead of 17.6 on a progress report.
    """
    page = doc[pageno]
    matrix = page.rotation_matrix if page.rotation else None

    def place(bbox) -> tuple[float, float, float, float]:
        if matrix is None:
            return tuple(bbox)
        rect = fitz.Rect(bbox) * matrix
        rect.normalize()
        return (rect.x0, rect.y0, rect.x1, rect.y1)

    out: dict = {}
    try:
        data = page.get_text("rawdict", clip=clip)
    except Exception:
        data = {}
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                chars = span.get("chars", [])
                if not chars:
                    continue
                box = place(span["bbox"])
                out[tuple(round(v, 2) for v in box)] = [
                    (lambda c: (c[0], c[2]))(place(c["bbox"])) for c in chars
                ]
    return out


def split_at_dividers(
    doc: "fitz.Document", pageno: int, runs: list[Run], rules: "Rules"
) -> list[Run]:
    """Cut runs that a drawn vertical rule passes through.

    MuPDF merges characters sharing a baseline and a style into one span, and
    it does that straight across a table's cell boundary when the cells abut: a
    progress report's header row arrives as the single run "S.No Subject Name",
    whose midpoint falls in the second column, so the first column arrives
    empty and the header reads one cell out of step with every row below it.

    A drawn divider is not a hint about where a boundary lies -- it is the
    boundary (FR-30). The cut is made only in the white *between* two
    characters: a rule crossing a glyph's own box is a strike-through or a
    piece of art, and nothing that passes through a letter is a cell edge.

    The text is untouched -- the pieces concatenate to exactly what arrived --
    so this is invisible to the content check (SR-1) and to locating, which has
    already happened.
    """
    if not rules or not rules.vertical:
        return runs

    def crossings_of(run: Run) -> list[float]:
        return sorted(
            x
            for x, y0, y1 in rules.vertical
            if run.bbox[0] + DIVIDER_EDGE_MARGIN
            < x
            < run.bbox[2] - DIVIDER_EDGE_MARGIN
            and y0 <= run.bbox[1] + 1
            and y1 >= run.bbox[3] - 1
        )

    # Which runs are crossed at all is answered from geometry already in hand;
    # only they decide how much of the page has to be read a character at a
    # time, and on most pages the answer is none of it.
    straddling = {id(r): c for r in runs if (c := crossings_of(r))}
    if not straddling:
        return runs
    crossed = [r for r in runs if id(r) in straddling]
    chars = _span_char_boxes(
        doc,
        pageno,
        fitz.Rect(
            min(r.bbox[0] for r in crossed) - 2,
            min(r.bbox[1] for r in crossed) - 2,
            max(r.bbox[2] for r in crossed) + 2,
            max(r.bbox[3] for r in crossed) + 2,
        ),
    )

    out: list[Run] = []
    for run in runs:
        crossings = straddling.get(id(run))
        boxes = (
            chars.get(tuple(round(v, 2) for v in run.bbox)) if crossings else None
        )
        # A count that disagrees means this is not the span it was read from --
        # nothing is guessed at from a partial match.
        if not boxes or len(boxes) != len(run.text):
            out.append(run)
            continue
        cuts = sorted(
            {
                i
                for x in crossings
                for i in range(1, len(boxes))
                if boxes[i - 1][1] <= x <= boxes[i][0]
                # ...or inside a character that draws nothing. MuPDF's char
                # boxes *tile*: each one ends exactly where the next begins, so
                # the white this was looking for between two of them is almost
                # never there. The white between two cells is the space
                # character's own box -- "1 Fleet Intelligence" is one span, the
                # divider falls at x=90 and the space runs 87 to 93 -- so the
                # test as written could only ever fire where a span happened to
                # have a real gap, and a serial-number column arrived empty with
                # its numbers glued to the task beside them. A rule through a
                # space passes through no ink; a rule through a *drawn* glyph is
                # a strike-through, which is the distinction meant all along.
                or (boxes[i - 1][0] <= x <= boxes[i - 1][1]
                    and run.text[i - 1].isspace())
            }
        )
        if not cuts:
            out.append(run)
            continue
        for a, b in zip([0] + cuts, cuts + [len(boxes)]):
            if a >= b:
                continue
            out.append(
                replace(
                    run,
                    text=run.text[a:b],
                    bbox=(
                        min(c[0] for c in boxes[a:b]),
                        run.bbox[1],
                        max(c[1] for c in boxes[a:b]),
                        run.bbox[3],
                    ),
                )
            )
    return out


def split_at_links(
    doc: "fitz.Document", pageno: int, runs: list[Run]
) -> list[Run]:
    """Cut runs that a link annotation covers only part of, and link that part.

    A link is an area, and MuPDF's spans know nothing of it: a phrase linked in
    the middle of a sentence set in one face is one span, and `attach_links`
    -- which asks whether the link covers most of the *run* -- rightly says
    no. TeX's hyperref, and any producer that does not recolour its links,
    writes every mid-sentence link this way, so the linked words arrived
    plain. Docs' export recolours them and so splits the span, which is the
    only reason the syllabus's links ever travelled.

    Same doctrine as `split_at_dividers`: the annotation states where the link
    starts and stops, the cut is made only between two characters (within
    `LINK_EDGE_TOL` of the annotation's edge -- a producer pads its click
    target a shade), the pieces concatenate to exactly what arrived, and it
    runs after locating, so SR-1 and the matcher never see it.
    """
    page = doc[pageno]
    links = page_links(page)
    if not links:
        return runs
    matrix = page.rotation_matrix if page.rotation else None
    placed = []
    for (x0, y0, x1, y1), target in links:
        if matrix is not None:
            rect = fitz.Rect(x0, y0, x1, y1) * matrix
            rect.normalize()
            x0, y0, x1, y1 = rect.x0, rect.y0, rect.x1, rect.y1
        placed.append(((x0, y0, x1, y1), target))

    def partial(run: Run):
        """The links crossing this run's interior, when it is not already theirs."""
        if run.link:
            return []
        width = run.bbox[2] - run.bbox[0]
        if width <= 0:
            return []
        out = []
        for (x0, y0, x1, y1), target in placed:
            if not y0 <= (run.bbox[1] + run.bbox[3]) / 2 <= y1:
                continue
            overlap = min(run.bbox[2], x1) - max(run.bbox[0], x0)
            if overlap > 0 and overlap < width * LINK_COVERAGE:
                out.append(((x0, x1), target))
        return out

    straddling = {id(r): c for r in runs if (c := partial(r))}
    if not straddling:
        return runs
    crossed = [r for r in runs if id(r) in straddling]
    chars = _span_char_boxes(
        doc,
        pageno,
        fitz.Rect(
            min(r.bbox[0] for r in crossed) - 2,
            min(r.bbox[1] for r in crossed) - 2,
            max(r.bbox[2] for r in crossed) + 2,
            max(r.bbox[3] for r in crossed) + 2,
        ),
    )
    out: list[Run] = []
    for run in runs:
        spans = straddling.get(id(run))
        boxes = chars.get(tuple(round(v, 2) for v in run.bbox)) if spans else None
        if not boxes or len(boxes) != len(run.text):
            out.append(run)
            continue

        def boundary(x: float) -> int | None:
            # The character boundary nearest the annotation's edge, if any is
            # close enough; the run's own ends count.
            best, dist = None, LINK_EDGE_TOL
            for i in range(0, len(boxes) + 1):
                edge = boxes[i][0] if i < len(boxes) else boxes[-1][1]
                if abs(edge - x) <= dist:
                    best, dist = i, abs(edge - x)
            return best

        cuts: dict[int, str | None] = {}
        for (x0, x1), target in spans:
            a, b = boundary(x0), boundary(x1)
            if a is None or b is None or b <= a:
                continue
            cuts[a] = target
            cuts.setdefault(b, None)
        edges = sorted(i for i in cuts if 0 < i < len(boxes))
        if not edges:
            out.append(run)
            continue
        current: str | None = None
        for a, b in zip([0] + edges, edges + [len(boxes)]):
            if a in cuts:
                current = cuts[a]
            if a >= b:
                continue
            out.append(
                replace(
                    run,
                    text=run.text[a:b],
                    link=current or "",
                    bbox=(
                        min(c[0] for c in boxes[a:b]),
                        run.bbox[1],
                        max(c[1] for c in boxes[a:b]),
                        run.bbox[3],
                    ),
                )
            )
    return out


# How far a link annotation's edge may sit from the nearest character
# boundary and still be read as that boundary. Producers pad the click target
# by a point or so; a whole character's width would be a different word.
LINK_EDGE_TOL = 2.0


# A picture smaller than this is a spacer or an artifact; one covering more of
# the page than this is a scanned page or a watermark, which is a different
# problem than a placed image.
PICTURE_MIN_SIZE = 8.0
PICTURE_MAX_PAGE_FRACTION = 0.5
PICTURE_ZOOM = 3.0


def extract_pictures(doc: "fitz.Document", pageno: int) -> list:
    """Images the page places, rendered to PNG at their displayed positions.

    Rendered from the page region rather than decoded from the embedded
    stream: the region render composites soft masks, spot colours and CMYK
    exactly as displayed, where the raw stream would need a converter for
    each. The bytes differ; the pixels do not.
    """
    from .structure import Picture

    page = doc[pageno]
    page_area = page.rect.width * page.rect.height or 1.0
    matrix = page.rotation_matrix if page.rotation else None
    out: list = []
    try:
        infos = page.get_image_info(xrefs=True)
    except Exception:
        return out
    for info in infos:
        rect = fitz.Rect(info["bbox"])
        if matrix is not None:
            rect = rect * matrix
            rect.normalize()
        if rect.width < PICTURE_MIN_SIZE or rect.height < PICTURE_MIN_SIZE:
            continue
        if rect.width * rect.height >= page_area * PICTURE_MAX_PAGE_FRACTION:
            continue
        clip = fitz.Rect(info["bbox"]) & page.rect
        if clip.is_empty:
            continue
        try:
            zoom = PICTURE_ZOOM if max(clip.width, clip.height) <= 300 else 1.5
            png = page.get_pixmap(
                matrix=fitz.Matrix(zoom, zoom), clip=clip
            ).tobytes("png")
        except Exception:
            continue
        out.append(Picture((rect.x0, rect.y0, rect.x1, rect.y1), png))
    return out


@dataclass
class Box:
    """A drawn enclosure: a stroked (possibly round-cornered) rectangle.

    A box is a *container*. Its content is a document of its own, laid out
    against the box's own margins; lines in two different boxes are unrelated
    however neatly they share a baseline. Reading them without the boxes
    merged an itinerary's fare table row-wise into the GST panel beside it --
    and lost the borders the document actually draws.
    """

    bbox: tuple[float, float, float, float]
    color: int = 0x222222  # stroke colour, for reproducing the border


# A box must be big enough to contain content: anything smaller is a checkbox,
# an icon frame or a button.
BOX_MIN_WIDTH = 60.0
BOX_MIN_HEIGHT = 28.0
# Every point of the path must hug the bounding box's perimeter for the path
# to be an outline rather than art that happens to be closed.
BOX_PERIMETER_TOL = 3.5
# A box covering most of the page is a page frame -- decoration around
# everything, not a container of anything in particular.
BOX_MAX_PAGE_FRACTION = 0.70


def extract_boxes(doc: "fitz.Document", pageno: int) -> list[Box]:
    """Drawn container boxes on a page, in display space."""
    page = doc[pageno]
    matrix = page.rotation_matrix if page.rotation else None
    page_area = page.rect.width * page.rect.height or 1.0
    out: list[Box] = []
    for path in _drawings(page):
        if path.get("type") not in ("s", "fs"):
            continue  # a fill is a panel; the Backdrop already reads those
        rect = fitz.Rect(path["rect"])
        if rect.width < BOX_MIN_WIDTH or rect.height < BOX_MIN_HEIGHT:
            continue
        if rect.width * rect.height >= page_area * BOX_MAX_PAGE_FRACTION:
            continue
        points = [
            p
            for item in path.get("items", [])
            for p in item[1:]
            if isinstance(p, fitz.Point)
        ]
        if item_rects := [
            item[1] for item in path.get("items", []) if item[0] == "re"
        ]:
            for r in item_rects:
                points += [fitz.Point(r.x0, r.y0), fitz.Point(r.x1, r.y1)]
        if len(points) < 4:
            continue
        if not all(
            min(abs(p.x - rect.x0), abs(p.x - rect.x1)) <= BOX_PERIMETER_TOL
            or min(abs(p.y - rect.y0), abs(p.y - rect.y1)) <= BOX_PERIMETER_TOL
            for p in points
        ):
            continue  # a closed path with interior ink is art, not an outline
        if matrix is not None:
            rect = rect * matrix
            rect.normalize()
        color = path.get("color")
        rgb = (
            (int(color[0] * 255) << 16)
            | (int(color[1] * 255) << 8)
            | int(color[2] * 255)
            if color
            else 0x222222
        )
        box = Box((rect.x0, rect.y0, rect.x1, rect.y1), rgb)
        # A double-stroked outline is one box, not two.
        if not _same_box(box, out):
            out.append(box)
    for box in _edge_drawn_boxes(page, matrix):
        if not _same_box(box, out):
            out.append(box)
    return out


def _same_box(box: Box, boxes: list[Box]) -> bool:
    return any(
        all(abs(box.bbox[k] - b.bbox[k]) < 3 for k in range(4)) for b in boxes
    )


# How far apart two edges may be and still meet at a corner. CSS borders and
# Word cell borders are drawn one side at a time and meet exactly; a hairline
# of slack covers rounding.
BOX_CORNER_TOL = 1.5


def _edge_drawn_boxes(page, matrix) -> list[Box]:
    """Boxes whose border is drawn one side at a time.

    A browser rendering CSS, and Word drawing a table, stroke a rectangle as
    four separate segments -- top, bottom, left, right -- and no single path
    is closed, so `extract_boxes` saw nothing where a CXO brief drew six KPI
    cards and three callout boxes, and the cards pasted as three tab-stop rows
    that ran off the right margin.

    Four segments meeting at their corners are one rectangle. What keeps a
    table's cells from arriving as boxes is that a table's cells *share*
    their edges -- the line between two cells is one segment serving both --
    while a card's border is its own: a rectangle whose edge is also the edge
    of another rectangle is a cell of a lattice, which `find_ruled_tables`
    reads, and is refused here.
    """
    hs: list[tuple[float, float, float, object]] = []  # (y, x0, x1, colour)
    vs: list[tuple[float, float, float, object]] = []  # (x, y0, y1, colour)
    for path in _drawings(page):
        if path.get("type") != "s":
            continue
        for item in path.get("items", []):
            if item[0] != "l":
                continue
            a, b = item[1], item[2]
            if abs(a.y - b.y) <= 0.5 and abs(a.x - b.x) >= RULE_MIN_LENGTH:
                hs.append((a.y, min(a.x, b.x), max(a.x, b.x), path.get("color")))
            elif abs(a.x - b.x) <= 0.5 and abs(a.y - b.y) >= RULE_MIN_LENGTH:
                vs.append((a.x, min(a.y, b.y), max(a.y, b.y), path.get("color")))
    if not hs or not vs:
        return []

    def near(a: float, b: float) -> bool:
        return abs(a - b) <= BOX_CORNER_TOL

    rects: list[tuple[float, float, float, float, object]] = []
    for y0, hx0, hx1, colour in hs:
        if hx1 - hx0 < BOX_MIN_WIDTH:
            continue
        for y1, bx0, bx1, _ in hs:
            if y1 - y0 < BOX_MIN_HEIGHT or not (near(hx0, bx0) and near(hx1, bx1)):
                continue
            left = any(near(x, hx0) and near(a, y0) and near(b, y1) for x, a, b, _ in vs)
            right = any(near(x, hx1) and near(a, y0) and near(b, y1) for x, a, b, _ in vs)
            if left and right:
                rects.append((hx0, y0, hx1, y1, colour))
    # A rectangle sharing an edge line with another is a lattice cell.
    def shares_edge(r, others) -> bool:
        x0, y0, x1, y1, _ = r
        for o in others:
            if o is r:
                continue
            ox0, oy0, ox1, oy1, _ = o
            # Same horizontal line, overlapping in x; or same vertical line,
            # overlapping in y.
            if (near(y0, oy0) or near(y0, oy1) or near(y1, oy0) or near(y1, oy1)) and min(x1, ox1) - max(x0, ox0) > BOX_CORNER_TOL:
                if near(y0, oy1) or near(y1, oy0) or (near(y0, oy0) and near(y1, oy1) and (near(x0, ox1) or near(x1, ox0))):
                    return True
            if (near(x0, ox0) or near(x0, ox1) or near(x1, ox0) or near(x1, ox1)) and min(y1, oy1) - max(y0, oy0) > BOX_CORNER_TOL:
                if near(x0, ox1) or near(x1, ox0):
                    return True
        return False

    def covered(segments, lo, hi, span) -> float:
        """How much of `lo..hi` collinear segments cover, overlaps counted once."""
        parts = sorted((max(a, lo), min(b, hi)) for a, b in segments if min(b, hi) > max(a, lo))
        total, cursor = 0.0, lo
        for a, b in parts:
            a = max(a, cursor)
            if b > a:
                total += b - a
                cursor = b
        return total / max(span, 1.0)

    def latticed(r) -> bool:
        """Strokes inside the rectangle spanning most of it: a table's own
        border, whose interior the lattice reader owns. Collinear pieces
        count together -- Word draws a row rule one cell at a time."""
        x0, y0, x1, y1, _ = r
        w, h = x1 - x0, y1 - y0
        rows: dict[float, list] = {}
        for y, a, b, _ in hs:
            if y0 + BOX_CORNER_TOL < y < y1 - BOX_CORNER_TOL:
                key = round(y * 2) / 2
                rows.setdefault(key, []).append((a, b))
        if any(covered(segs, x0, x1, w) >= 0.6 for segs in rows.values()):
            return True
        cols: dict[float, list] = {}
        for x, a, b, _ in vs:
            if x0 + BOX_CORNER_TOL < x < x1 - BOX_CORNER_TOL:
                key = round(x * 2) / 2
                cols.setdefault(key, []).append((a, b))
        return any(covered(segs, y0, y1, h) >= 0.6 for segs in cols.values())

    page_area = page.rect.width * page.rect.height or 1.0
    out: list[Box] = []
    for r in rects:
        x0, y0, x1, y1, colour = r
        if (x1 - x0) * (y1 - y0) >= page_area * BOX_MAX_PAGE_FRACTION:
            continue
        if shares_edge(r, rects) or latticed(r):
            continue
        rect = fitz.Rect(x0, y0, x1, y1)
        if matrix is not None:
            rect = rect * matrix
            rect.normalize()
        rgb = (
            (int(colour[0] * 255) << 16) | (int(colour[1] * 255) << 8) | int(colour[2] * 255)
            if colour
            else 0x222222
        )
        out.append(Box((rect.x0, rect.y0, rect.x1, rect.y1), rgb))
    return out


@dataclass
class Mark:
    """A small drawn glyph standing in for a character -- typically a bullet."""

    x0: float
    x1: float
    y: float  # vertical centre
    size: float


# Bullets are drawn at a fraction of the text size. Anything much larger is an
# icon, a rule cap or a logo.
MARK_MAX_SIZE = 10.0
MARK_MIN_SIZE = 1.0


def _on_rule(rect, rules: "Rules | None") -> bool:
    """Whether a small fill is a piece of a drawn rule rather than a glyph.

    A border drawn cell by cell needs its corners and its seams filled in, and
    those arrive as square fills two points across -- exactly the size and shape
    of a bullet. On a progress report the four corners of the student-details
    box became bullets in front of two of its lines, so the paste opened with a
    list the document does not have.

    What separates them is where the ink sits: a bullet stands alone in the
    white beside its text, and a corner or a seam lies *on* a rule, within its
    own width of that rule's line and of one of its ends. Nothing is judged by
    size, because at this size the two are the same shape.
    """
    if not rules:
        return False
    cx, cy = (rect.x0 + rect.x1) / 2.0, (rect.y0 + rect.y1) / 2.0
    slack = max(rect.width, rect.height)
    return any(
        abs(cy - y) <= slack and a - slack <= cx <= b + slack
        for y, a, b in rules.horizontal
    ) or any(
        abs(cx - x) <= slack and a - slack <= cy <= b + slack
        for x, a, b in rules.vertical
    )


def extract_marks(
    doc: "fitz.Document", pageno: int, rules: "Rules | None" = None
) -> list[Mark]:
    """Small filled shapes that act as typographic marks.

    Many documents set list bullets as vector art rather than characters. They
    are then absent from the text layer entirely, so no application -- Preview
    included -- can select them, and a copy of a bulleted list arrives as bare
    paragraphs. Recovering them from the drawings restores the list, and costs
    nothing in fidelity because the list markup carries no characters of its own.

    Given the page's rules, ink that belongs to one is not offered as a mark.
    """
    page = doc[pageno]
    matrix = page.rotation_matrix if page.rotation else None
    marks: list[Mark] = []
    drawings = _drawings(page)

    for path in drawings:
        if path.get("type") not in ("f", "fs") or not path.get("fill"):
            continue
        rect = path.get("rect")
        if rect is None:
            continue
        if matrix is not None:
            rect = rect * matrix
            rect.normalize()
        w, h = rect.width, rect.height
        if not (MARK_MIN_SIZE < w <= MARK_MAX_SIZE and MARK_MIN_SIZE < h <= MARK_MAX_SIZE):
            continue
        if not (0.5 <= (w / h if h else 0) <= 2.0):  # roughly square
            continue
        if _on_rule(rect, rules):
            continue
        marks.append(
            Mark(x0=rect.x0, x1=rect.x1, y=(rect.y0 + rect.y1) / 2.0, size=max(w, h))
        )
    return marks


def unreported_markers(
    doc: "fitz.Document", pageno: int, captured: list[Run]
) -> list[Mark]:
    """Bullet characters on the page that the capture does not contain.

    A bullet is frequently stored in the content stream *after* the text it
    introduces -- every bullet in a Word-produced document is. An application
    reports its selection in its own order, so a drag that ends on such an item
    stops just before that item's own bullet: the user plainly selected the
    item, and the bullet is nonetheless missing, leaving the last item of a
    selection as a bare paragraph while every item above it is a list item.

    Whether a marker was reported is an accident of storage order, so it must
    not decide whether the item is a list item. The missing bullet is offered as
    a mark instead, and the list markup draws it -- exactly the treatment a
    bullet set as vector art already gets, and equally free of characters, so
    the content check is untouched.
    """
    from .structure import BULLET_GLYPH

    have = {(round(r.x0, 1), round(r.y0, 1), r.text) for r in captured}
    return [
        Mark(x0=r.x0, x1=r.x1, y=r.mid_y, size=r.size)
        for r in extract_runs(doc, pageno)
        if BULLET_GLYPH.match(r.text.strip())
        and (round(r.x0, 1), round(r.y0, 1), r.text) not in have
    ]


# ---------------------------------------------------------------------------
# Filled areas
#
# Between a hairline rule and a bullet sits the ink modern documents actually use
# to draw structure: the solid rectangle. It bands the rows of a table, panels a
# callout, and highlights a heading. Treating it as one page-wide backdrop loses
# both -- and worse than losing them, it paints a navy header row's near-white
# type onto the page's own pale fill, where nobody can read it.
# ---------------------------------------------------------------------------


@dataclass
class Fill:
    """A solid rectangle of colour, in paint order."""

    x0: float
    y0: float
    x1: float
    y1: float
    color: int

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)


def _rgb_int(fill) -> int:
    return (
        (int(round(fill[0] * 255)) << 16)
        | (int(round(fill[1] * 255)) << 8)
        | int(round(fill[2] * 255))
    )


# At or above this luminance a fill is indistinguishable from the page a
# destination will paste onto, so stating it adds markup and no information.
NEAR_WHITE = 235
# A tinted fill stays visible against white further up the scale than a grey.
NEAR_WHITE_TINTED = 245
TINT_SPREAD = 8


# Rounding between the content stream's floats and the rasteriser's bytes moves
# a channel by one. Anything further apart is a different colour, not the same
# one measured twice.
COLOR_TOLERANCE = 8


def _close(a: int, b: int) -> bool:
    return all(
        abs(((a >> s) & 0xFF) - ((b >> s) & 0xFF)) <= COLOR_TOLERANCE
        for s in (16, 8, 0)
    )


def near_white(color: int | None) -> bool:
    """Whether a fill is indistinguishable from the page it will be pasted on.

    Luminance alone missed the CXO brief's badges: a warm tan at 237.7 and a
    pale green at 235.6 sit visibly against the white beside them, while a
    neutral grey at the same luminance does not. A tinted fill -- channels
    apart by more than `TINT_SPREAD` -- has to be brighter still to vanish.
    """
    if color is None:
        return True
    r, g, b = (color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    tinted = max(r, g, b) - min(r, g, b) > TINT_SPREAD
    return lum >= (NEAR_WHITE_TINTED if tinted else NEAR_WHITE)


def extract_fills(doc: "fitz.Document", pageno: int) -> list[Fill]:
    """Every solid rectangle painted on a page, earliest first.

    Only rectangles: a filled curve is a bullet or a logo, not a backdrop, and
    reading its bounding box as one would paint whole paragraphs the colour of a
    decoration that happens to sit beside them.
    """
    page = doc[pageno]
    matrix = page.rotation_matrix if page.rotation else None
    out: list[Fill] = []

    for path in _drawings(page):
        if path.get("type") not in ("f", "fs"):
            continue
        fill = path.get("fill")
        if not fill or len(fill) < 3:
            continue
        color = _rgb_int(fill)
        for item in path.get("items", []):
            if item[0] != "re":
                continue
            rect = item[1]
            if matrix is not None:
                rect = rect * matrix
                rect.normalize()
            if min(rect.width, rect.height) <= RULE_MAX_THICKNESS:
                continue  # a thin rectangle is a rule, and is read as one
            out.append(
                Fill(x0=rect.x0, y0=rect.y0, x1=rect.x1, y1=rect.y1, color=color)
            )
    return out


# A fill must cover this much of a region before it counts as that region's
# backdrop. Text sits inside its band with room to spare, so the bar is high.
BACKDROP_COVERAGE = 0.9

# Enough to read flat colour off, far too coarse to read text from. The backdrop
# question is "what colour is this area", which survives any amount of blur.
PIXEL_ZOOM = 0.25
# Sampling every pixel of a page-sized fill is wasted work; a few thousand
# settle a flat colour, and the mode is unmoved by which ones they are.
PIXEL_SAMPLES = 2500


class Pixels:
    """The page as it renders, for the question the content stream cannot answer.

    A fill's declared colour is not the colour a reader sees. Blend modes, soft
    masks, transparency groups, spot inks and overprint all recolour it on the
    way to the page, and none of them arrive alongside the path -- a rectangle
    reported as opaque pale blue is drawn, in one of the documents this was built
    against, as ochre. Reproducing the declared colour there is not a small
    inaccuracy: it repaints a whole table in a colour that appears nowhere in the
    document.

    The rendered pixels are, by definition, what the document looks like, and
    FR-7 already puts them in evidence. So the backdrop is read from them.
    """

    @staticmethod
    def of(page) -> "Pixels | None":
        """Rasterise a page, or report that it could not be rasterised.

        Rendering is how the backdrop is made accurate, not how it is obtained:
        without it the declared fill still answers, and answers correctly on
        every page that composites nothing. So a page MuPDF declines to render
        -- there are real ones; its display list has a hard size limit -- must
        cost the colour's precision and nothing else. It used to cost the whole
        capture.
        """
        try:
            return Pixels(page)
        except Exception:
            return None

    def __init__(self, page):
        pix = page.get_pixmap(
            matrix=fitz.Matrix(PIXEL_ZOOM, PIXEL_ZOOM),
            colorspace=fitz.csRGB,
            alpha=False,
        )
        self.buf = pix.samples
        self.width, self.height = pix.width, pix.height
        self.stride, self.channels = pix.stride, pix.n
        self.origin = (page.rect.x0, page.rect.y0)

    def modal(self, rect: tuple[float, float, float, float]) -> int | None:
        """The commonest colour inside a region: what is painted behind it.

        The mode rather than the mean, because type is a minority of any area a
        person would call shaded, and averaging would blend the words into the
        wall. The edges are trimmed first, since a rectangle's outermost pixels
        are antialiased against whatever lies beneath it.
        """
        ox, oy = self.origin
        inset = 1.0 / PIXEL_ZOOM
        x0 = int((min(rect[0], rect[2]) - ox + inset) * PIXEL_ZOOM)
        y0 = int((min(rect[1], rect[3]) - oy + inset) * PIXEL_ZOOM)
        x1 = int((max(rect[0], rect[2]) - ox - inset) * PIXEL_ZOOM) + 1
        y1 = int((max(rect[1], rect[3]) - oy - inset) * PIXEL_ZOOM) + 1
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.width, x1), min(self.height, y1)
        if x1 <= x0 or y1 <= y0:
            return None

        step = max(1, int((((x1 - x0) * (y1 - y0)) / PIXEL_SAMPLES) ** 0.5))
        tally: dict[int, int] = {}
        n = self.channels
        for y in range(y0, y1, step):
            row = y * self.stride
            for x in range(x0, x1, step):
                i = row + x * n
                key = (self.buf[i] << 16) | (self.buf[i + 1] << 8) | self.buf[i + 2]
                tally[key] = tally.get(key, 0) + 1
        if not tally:
            return None
        return max(tally.items(), key=lambda kv: kv[1])[0]


class Backdrop:
    """What colour is painted behind any given region of a page.

    Colour is only half of contrast. A page that sets pale type on a dark panel
    is perfectly legible until the type is lifted onto a white document, at which
    point faithfully preserving the text colour alone renders it invisible. The
    backdrop is part of the formatting and has to travel with it -- and it has to
    travel per region, because a document that paints one panel usually paints
    several. Answering with a single page-wide colour is not merely incomplete:
    it puts a header row's white type onto the body's pale fill and erases it.
    """

    def __init__(self, fills: list[Fill], pixels: "Pixels | None" = None):
        self.fills = fills
        self.pixels = pixels
        self._rendered: dict[int, int | None] = {}

    def color_of(self, index: int) -> int:
        """The colour a fill is actually drawn in, cached.

        The path says what ink was asked for; the page shows what was laid down.
        Where the two agree the declared value is preferred, because it is exact
        and the rasteriser rounds. Where they disagree something recoloured the
        fill between the two -- a blend mode, a mask, a spot ink -- and the page
        is then the only one of the pair telling the truth.
        """
        if index not in self._rendered:
            fill = self.fills[index]
            found = None
            if self.pixels is not None:
                found = self.pixels.modal((fill.x0, fill.y0, fill.x1, fill.y1))
            if found is None or _close(found, fill.color):
                found = fill.color
            self._rendered[index] = found
        return self._rendered[index]

    def _covering(self, region: tuple[float, float, float, float]) -> int | None:
        x0, y0, x1, y1 = region
        area = max(1.0, (x1 - x0) * (y1 - y0))
        found: int | None = None
        for index, fill in enumerate(self.fills):  # later paths paint over earlier
            covered = max(0.0, min(fill.x1, x1) - max(fill.x0, x0)) * max(
                0.0, min(fill.y1, y1) - max(fill.y0, y0)
            )
            if covered >= area * BACKDROP_COVERAGE:
                found = index
        return found

    def behind(
        self, region: tuple[float, float, float, float]
    ) -> int | None:
        """The colour of the topmost fill covering `region`, or None if bare."""
        index = self._covering(region)
        return None if index is None else self.color_of(index)

    def page(self, region: tuple[float, float, float, float]) -> int | None:
        """The backdrop for the selection as a whole, if it is worth stating."""
        color = self.behind(region)
        return None if near_white(color) else color


# A stack must have at least this many bands before it reads as a set of rows
# rather than as one panel with a stripe.
BAND_MIN_COUNT = 3
# How far apart two bands' edges may sit and still be the same boundary.
BAND_EDGE_TOL = 3.0
# How much of the wider band the narrower must cover to be the same stack.
BAND_EXTENT_OVERLAP = 0.9


@dataclass
class Band:
    """A stack of contiguous filled rows: a table drawn in fills, not strokes."""

    x0: float
    x1: float
    edges: list[float]  # n + 1 boundaries bounding n rows

    @property
    def top(self) -> float:
        return self.edges[0]

    @property
    def bottom(self) -> float:
        return self.edges[-1]


def find_bands(backdrop: "Backdrop", base: float) -> list[Band]:
    """Stacks of abutting fills of alternating colour.

    Where a table is drawn with strokes, the rules are its structure. Where it is
    drawn with fills -- which is how nearly every table designed in the last
    decade is drawn -- the bands are. The two are the same evidence in different
    ink, and a boundary between two differently coloured bands is exactly as
    visible to a reader as a hairline between them.

    Requiring the colour to *change* at each boundary is what keeps this from
    firing on a panel that happens to be emitted as several abutting rectangles:
    where the colour does not change there is no boundary to see, so there is no
    row to report. Requiring three bands means at least two rows plus the
    boundary between them, which no single stripe can produce.
    """
    candidates = sorted(
        (
            (i, f)
            for i, f in enumerate(backdrop.fills)
            if f.height >= max(base * 0.8, 4.0) and f.width > base
        ),
        key=lambda pair: (pair[1].y0, pair[1].x0),
    )
    if len(candidates) < BAND_MIN_COUNT:
        return []

    def joins(a: tuple[int, Fill], b: tuple[int, Fill]) -> bool:
        if abs(b[1].y0 - a[1].y1) > BAND_EDGE_TOL:
            return False
        # Compared as drawn, not as declared: two bands a blend mode renders the
        # same colour have no boundary between them however different the ink
        # they asked for was.
        if backdrop.color_of(a[0]) == backdrop.color_of(b[0]):
            return False
        overlap = min(a[1].x1, b[1].x1) - max(a[1].x0, b[1].x0)
        return overlap >= max(a[1].width, b[1].width) * BAND_EXTENT_OVERLAP

    chains: list[list[tuple[int, Fill]]] = [[candidates[0]]]
    for entry in candidates[1:]:
        if joins(chains[-1][-1], entry):
            chains[-1].append(entry)
        else:
            chains.append([entry])

    out: list[Band] = []
    for chain in chains:
        if len(chain) < BAND_MIN_COUNT:
            continue
        rects = [f for _, f in chain]
        edges = [rects[0].y0]
        for a, b in zip(rects, rects[1:]):
            edges.append((a.y1 + b.y0) / 2.0)  # bands may overlap by a hair
        edges.append(rects[-1].y1)
        out.append(
            Band(
                x0=min(f.x0 for f in rects),
                x1=max(f.x1 for f in rects),
                edges=edges,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Underlines
# ---------------------------------------------------------------------------

# A rule counts as a run's underline when it lies within this fraction of the
# type size of the run's own baseline, covers this much of its width, and
# reaches no further past either end than this.
UNDERLINE_DROP = 0.45
UNDERLINE_RISE = 0.25
UNDERLINE_COVERAGE = 0.75
UNDERLINE_OVERHANG = 0.5
# Rules of this same extent, repeated this many times, are a grid.
UNDERLINE_FAMILY = 3
UNDERLINE_FAMILY_TOL = 2.0


def _one_off(rules: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Rules that are not one of a repeated family of the same extent.

    An underline is drawn under one particular phrase, so its extent is that
    phrase's. Several rules starting and ending at the same two x positions are
    not several underlines: they are the row edges of a grid whose cells happen
    to be exactly as wide as the labels in them, which is the normal case for a
    form. Without this, every label in the header of a bank statement came out
    underlined.
    """
    out = []
    for rule in rules:
        kin = sum(
            1
            for other in rules
            if abs(other[1] - rule[1]) <= UNDERLINE_FAMILY_TOL
            and abs(other[2] - rule[2]) <= UNDERLINE_FAMILY_TOL
        )
        if kin < UNDERLINE_FAMILY:
            out.append(rule)
    return out


def mark_underlines(runs: list[Run], rules: Rules) -> None:
    """Set `underline` on every run a rule is drawn beneath.

    PDF has no underline attribute: an underlined word is a word with a line
    drawn under it, and MuPDF reports the two independently (C4). Recovering the
    attribute means noticing that a rule lies along a run's own baseline and
    spans it -- the same reading a person does.

    It must span it and stop. An underline begins and ends with the word it
    underlines, so a rule that runs on past either end belongs to something
    larger -- and the something larger is usually a table, whose row boundary
    sits exactly where the last line of every cell would want an underline.
    Without that bound, every bottom line of every ruled cell came out
    underlined.
    """
    if not rules or not rules.horizontal or not runs:
        return
    candidates = _one_off(rules.horizontal)
    if not candidates:
        return
    for run in runs:
        if not run.text.strip():
            continue
        size = max(run.size, 1.0)
        low = run.y1 - size * UNDERLINE_RISE
        high = run.y1 + size * UNDERLINE_DROP
        width = max(1.0, run.width)
        slack = max(size * UNDERLINE_OVERHANG, 2.0)
        for y, x0, x1 in candidates:
            if not (low <= y <= high):
                continue
            if x0 < run.x0 - slack or x1 > run.x1 + slack:
                continue
            if min(x1, run.x1) - max(x0, run.x0) >= width * UNDERLINE_COVERAGE:
                run.underline = True
                break


def _crosses(crossing, pos: float, lo: float, hi: float) -> bool:
    """Whether a rule of the other axis is drawn through the gap [lo, hi]."""
    return any(
        lo - RULE_MAX_THICKNESS <= x <= hi + RULE_MAX_THICKNESS
        and a - RULE_MAX_THICKNESS <= pos <= b + RULE_MAX_THICKNESS
        for x, a, b in crossing
    )


def _merge_collinear(
    segments: list[tuple[float, float, float]],
    tol: float = 2.0,
    crossing: list[tuple[float, float, float]] = (),
) -> list[tuple[float, float, float]]:
    """Merge segments lying on the same axis position into maximal spans.

    Clustered by position first, then merged along the axis within each
    cluster. Doing both in one chained pass let the *second* hairline of a
    doubled rule -- a border drawn as a thin filled rectangle arrives as its two
    long edges, a point apart -- reach back across a gap the document leaves.
    Three tables set side by side, each with a row boundary at the same height,
    fused into one rule spanning all three, and the outer two then lost that
    boundary to the wider extent and merged two of their rows.

    A gap that a rule of the other axis is drawn through is closed. A table's
    row boundary is drawn one cell at a time, so it arrives in pieces with a
    break wherever a column divider crosses -- the horizontal twin of FR-36,
    and it takes the same answer: a boundary interrupted by the divider that
    crosses it is still one boundary. The break can be no wider than a rule
    (`RULE_MAX_THICKNESS`), or nothing drawn could have made it, and something
    has to actually be drawn there. Both tests, because either alone is wrong:
    three tables in a row are separated by a gap whose two ends *are* verticals
    -- their own borders -- so the crossing test alone would join them; and two
    underlines on one line have no rule between them but sit a word apart, so
    the width test alone would not.
    """
    if not segments:
        return []
    clusters: list[tuple[float, list[list[float]]]] = []
    for pos, a, b in sorted(segments):
        # Against the cluster's first position, not its last, so a stack of
        # closely-spaced rules cannot drift into one.
        if clusters and pos - clusters[-1][0] <= tol:
            clusters[-1][1].append([pos, a, b])
        else:
            clusters.append((pos, [[pos, a, b]]))

    out: list[tuple[float, float, float]] = []
    for _, members in clusters:
        pos = min(m[0] for m in members)
        spans = sorted((m[1], m[2]) for m in members)
        merged: list[list[float]] = [list(spans[0])]
        for a, b in spans[1:]:
            gap = a - merged[-1][1]
            if gap <= tol or (
                gap <= RULE_MAX_THICKNESS
                and _crosses(crossing, pos, merged[-1][1], a)
            ):
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        out.extend((pos, m[0], m[1]) for m in merged)
    return sorted(out)


# ---------------------------------------------------------------------------
# Locating a selection inside the file
# ---------------------------------------------------------------------------


class PageIndex:
    """A searchable index of one page's characters, mapped back to their runs."""

    def __init__(self, runs: list[Run]):
        self.runs = runs
        self.raw = "".join(r.text for r in runs)
        # owner[i] = (run index, offset within that run) for raw character i
        self.owner: list[tuple[int, int]] = []
        for ri, r in enumerate(runs):
            for ci in range(len(r.text)):
                self.owner.append((ri, ci))
        self.folded, self.fold_map = fold_with_map(self.raw)

    def raw_span(self, fstart: int, fend: int) -> tuple[int, int] | None:
        """Project a folded-space match onto a raw character range."""
        if fstart >= fend or fend > len(self.fold_map):
            return None
        return self.fold_map[fstart], self.fold_map[fend - 1] + 1


# Below this similarity the match is not trustworthy and the caller should treat
# the page as not containing the selection.
MIN_MATCH_RATIO = 0.60
ANCHOR_LEN = 48


def locate(index: PageIndex, needle: str) -> tuple[int, int] | None:
    """Find `needle` in a page, returning a raw character range.

    Three strategies in decreasing confidence. Exact folded containment handles
    the overwhelming majority. Anchoring handles the case where the middle of the
    selection extracts differently (a ligature, a footnote marker) but the ends
    agree. Approximate matching is the last resort before giving up.
    """
    fneedle = fold(needle)
    if not fneedle:
        return None
    hay = index.folded

    # 1. Exact containment in folded space.
    pos = hay.find(fneedle)
    if pos >= 0:
        return index.raw_span(pos, pos + len(fneedle))

    # 2. Anchor on the ends.
    if len(fneedle) > ANCHOR_LEN * 2:
        head = hay.find(fneedle[:ANCHOR_LEN])
        tail = hay.rfind(fneedle[-ANCHOR_LEN:])
        if head >= 0 and tail >= 0 and tail + ANCHOR_LEN > head:
            return index.raw_span(head, tail + ANCHOR_LEN)

    # 3. Approximate: the longest common block, extended to the needle's length.
    matcher = difflib.SequenceMatcher(None, hay, fneedle, autojunk=False)
    block = matcher.find_longest_match(0, len(hay), 0, len(fneedle))
    if block.size < max(12, len(fneedle) * 0.25):
        return None
    start = max(0, block.a - block.b)
    end = min(len(hay), start + len(fneedle))
    ratio = difflib.SequenceMatcher(
        None, hay[start:end], fneedle, autojunk=False
    ).ratio()
    if ratio < MIN_MATCH_RATIO:
        return None
    return index.raw_span(start, end)


def slice_runs(index: PageIndex, start: int, end: int) -> list[Run]:
    """Return runs covering raw characters [start, end), trimmed at the edges.

    Partial runs get a proportionally interpolated bounding box. That is an
    approximation of glyph advance widths, but it is only ever used for layout
    clustering, never for content.
    """
    if start >= end:
        return []
    out: list[Run] = []
    by_run: dict[int, list[int]] = {}
    for raw_i in range(start, min(end, len(index.owner))):
        ri, ci = index.owner[raw_i]
        by_run.setdefault(ri, []).append(ci)

    for ri in sorted(by_run):
        src = index.runs[ri]
        offsets = by_run[ri]
        lo, hi = offsets[0], offsets[-1] + 1
        text = src.text[lo:hi]
        if not text:
            continue
        if lo == 0 and hi == len(src.text):
            out.append(src)
            continue
        # Interpolate the horizontal extent of the surviving characters.
        n = max(1, len(src.text))
        x0 = src.x0 + src.width * (lo / n)
        x1 = src.x0 + src.width * (hi / n)
        trimmed = Run(**{**src.__dict__, "text": text, "bbox": (x0, src.y0, x1, src.y1)})
        out.append(trimmed)
    return out


# ---------------------------------------------------------------------------
# Rendering (pixel evidence)
# ---------------------------------------------------------------------------


def render_region(
    doc: "fitz.Document", pageno: int, rect: tuple[float, float, float, float], zoom: float = 2.0
) -> bytes:
    """Render a page region to PNG bytes, as independent ground truth (FR-7)."""
    page = doc[pageno]
    pad = 6.0
    clip = fitz.Rect(
        max(0, rect[0] - pad),
        max(0, rect[1] - pad),
        min(page.rect.width, rect[2] + pad),
        min(page.rect.height, rect[3] + pad),
    )
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip)
    return pix.tobytes("png")
