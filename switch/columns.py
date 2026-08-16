"""Lay a selection out by its measured columns.

Two things sit side by side on a page for two different reasons and the
pipeline has always read them the same way: row by row, as *pairs* set to a
tab stop. That is right for a résumé's employer and location and wrong for a
syllabus whose right column is a stack of its own -- TAs, a two-line OFFICE
HOURS, a bullet, a two-line DROP-IN STUDY -- because a stack's second line has
nothing beside it, ends the run of pairs, and lands at the left margin as a
paragraph. The I-20 does the same with three columns of label/value stacks.

The pairs form exists because a tab stop was the only thing an HTML paste
could carry. Google Docs' own form (`gdocs.py`) carries a borderless table
with fixed column widths whose cells hold paragraphs -- which is exactly how a
person lays two stacks out in Docs -- so on that route the region can be laid
out the way the page is: one row, one cell per column, each cell a document.

What decides between the two forms is the evidence the pairs form cannot use
(CLAUDE.md, open item 5): a **row with text on the right side only**, or a
line that **continues the line above it inside its column**. Either says the
right side has a flow of its own. A band where every row has both sides and
nothing wraps is pairs and is left to the tab-stop path -- the résumé's dates
depend on it -- and the arrival card, a form of pairs with the odd left-only
row, is left alone by the same test.

Only the docs profile calls this. The HTML route is unchanged (C3: the
document form every destination has always received).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Line
from .structure import (
    _BARE_MARKER,
    Analysis,
    Divider,
    Table,
    _insert_dividers,
    analyse,
    body_size,
    find_candidates,
    find_ruled_tables,
    reading_order,
)

# A corridor is white no piece of any row in the band crosses. Pieces were
# already split wherever a gap is too wide to be word spacing, so any gap
# between two pieces on a row qualifies; this floor only keeps a hairline of
# white between two abutting pieces from counting.
MIN_CORRIDOR_EMS = 0.75
# Pieces of a column share a left edge within this; a right-aligned column
# (dates on a résumé) does not, and a line reaching its right edge there means
# nothing about wrapping.
EDGE_TOL_EMS = 0.4
# The body width a fresh Google Docs document gives a paste (US Letter, 1in
# margins). Column widths travel as shares of the selection's width and the
# type does not shrink with them (CLAUDE.md, whack-a-mole source 3), so a
# region from a 1366pt-wide statement gets 41pt for its label column and every
# word wraps. A region is laid out in columns only when each column's widest
# piece fits the width the destination will give it; otherwise it keeps the
# tab-stop rows it had, which the destination re-flows.
DEST_BODY_PT = 468.0


@dataclass
class Row:
    lines: list[Line]
    top: float
    bottom: float

    @property
    def spans(self) -> list[tuple[float, float]]:
        return sorted((l.bbox[0], l.bbox[2]) for l in self.lines)


@dataclass
class Band:
    kind: str  # "columns" | "flow"
    rows: list[Row]
    boundaries: list[float] = field(default_factory=list)  # kind == columns

    @property
    def lines(self) -> list[Line]:
        return [l for r in self.rows for l in r.lines]


def visual_rows(lines: list[Line]) -> list[Row]:
    """Pieces sharing a vertical band, top to bottom.

    A row is seeded by its first piece and never grows taller than that seed:
    a display glyph three lines high (the I-20's "F-1") would otherwise absorb
    every row it overlaps into one.
    """
    rows: list[Row] = []
    seeds: list[tuple[float, float]] = []
    for l in sorted(lines, key=lambda l: (l.bbox[1], l.bbox[0])):
        y0, y1 = l.bbox[1], l.bbox[3]
        placed = False
        for r, (s0, s1) in zip(reversed(rows[-3:]), reversed(seeds[-3:])):
            overlap = min(s1, y1) - max(s0, y0)
            taller = max(s1 - s0, y1 - y0)
            # Against the taller of the two: judged against the shorter, a
            # display glyph seeding a row takes every line it overlaps.
            if taller > 0 and overlap > 0.5 * taller:
                r.lines.append(l)
                r.top, r.bottom = min(r.top, y0), max(r.bottom, y1)
                placed = True
                break
        if not placed:
            rows.append(Row([l], y0, y1))
            seeds.append((y0, y1))
    rows.sort(key=lambda r: r.top)
    return rows


def _free(row: Row, left: float, right: float) -> list[tuple[float, float]]:
    """The white of a row between `left` and `right`, as intervals."""
    out = []
    cursor = left
    for x0, x1 in row.spans:
        if x0 > cursor:
            out.append((cursor, x0))
        cursor = max(cursor, x1)
    if right > cursor:
        out.append((cursor, right))
    return out


def _intersect(a, b):
    out = []
    for a0, a1 in a:
        for b0, b1 in b:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi > lo:
                out.append((lo, hi))
    return out


def _column_of(x: float, boundaries: list[float]) -> int:
    for i in range(len(boundaries) - 1):
        if x < boundaries[i + 1]:
            return i
    return len(boundaries) - 2


def _not_a_layout(rows: list[Row], per_row: list, ncols: int) -> bool:
    """Regions whose columns are not columns of text at all.

    A list marker hanging beside its wrapped item -- "ii." with three lines of
    text to its right -- has a corridor and right-only rows and is a list. An
    equation editor writes every glyph as its own piece, so a matrix has
    corridors between its entries and is a matrix (Known limits: no layout
    rule closes maths).
    """
    pieces = [l for r in rows for l in r.lines]

    def glyphic(l: Line) -> bool:
        t = l.text.strip()
        return len(t) <= 1 or all(0xE000 <= ord(ch) <= 0xF8FF for ch in t)

    if sum(1 for l in pieces if glyphic(l)) >= len(pieces) / 3:
        return True
    for c in range(ncols):
        cells = [l for cols in per_row for l in cols[c]]
        if cells and all(_BARE_MARKER.match(l.text.strip()) for l in cells):
            return True
    return False


def _is_stack(rows: list[Row], boundaries: list[float], base: float) -> bool:
    """Whether the right side has a flow of its own -- see the module docstring."""
    ncols = len(boundaries) - 1
    per_row = []
    for r in rows:
        cols = [[] for _ in range(ncols)]
        for l in r.lines:
            cols[_column_of((l.bbox[0] + l.bbox[2]) / 2, boundaries)].append(l)
        per_row.append(cols)
    if _not_a_layout(rows, per_row, ncols):
        return False
    # A row with nothing in the first column and something further right.
    for cols in per_row:
        if not cols[0] and any(cols[1:]):
            return True
    # A line continuing the line above it inside a left-aligned column: the
    # line above ran to the column's boundary -- close enough that the next
    # line's first word would not have fitted after it. Not "reaches the
    # widest line in the column": the widest line is flush with that by
    # construction, and "Co-Founder" under "Checkmate" read as a wrap.
    for c in range(ncols):
        stack = [cols[c] for cols in per_row if cols[c]]
        if len(stack) < 2:
            continue
        lefts = [min(l.bbox[0] for l in cell) for cell in stack]
        edge = min(lefts)
        left_aligned = sum(1 for x in lefts if x - edge <= EDGE_TOL_EMS * base) >= 0.6 * len(stack)
        if not left_aligned:
            continue
        boundary = boundaries[c + 1]
        # A boundary that is only the column's own widest line means nothing
        # about wrapping, and when every line in the column ends there it is
        # only that: two identical "June 11, 2026" under "Date of issue" and
        # "Date due" both reach the region's right edge because the edge *is*
        # them, and the second read as the first's overflow. A paragraph the
        # page broke has an end -- some line stops short of the boundary.
        for prev_cell, cur_cell in zip(stack, stack[1:]):
            last = max(prev_cell, key=lambda l: l.bbox[2])
            prev_right = last.bbox[2]
            # A line repeating the line above it, character for character,
            # is a repeated value, not its overflow: the invoice's "June 11,
            # 2026" under "June 11, 2026" both reach the region's edge because
            # the edge *is* them. Prose the page broke never repeats a line.
            if _same_text(last, min(cur_cell, key=lambda l: l.bbox[0])):
                continue
            first = min(cur_cell, key=lambda l: l.bbox[0])
            word = _first_word_width(first)
            # A wrap continues in the style it left off in. A value set under
            # its label changes weight and colour (the arrival card's MALE
            # under "Sex as indicated in passport") and is a new entry.
            if prev_right + word + 0.25 * base > boundary and _same_style(last, first):
                return True
    return False


def _same_text(a: Line, b: Line) -> bool:
    return " ".join(a.text.split()) == " ".join(b.text.split()) and bool(a.text.strip())


def _same_style(a: Line, b: Line) -> bool:
    ra, rb = a.runs[-1], b.runs[0]
    return (
        ra.family == rb.family
        and abs(ra.size - rb.size) <= 0.5
        and ra.weight == rb.weight
        and ra.bold == rb.bold
        and ra.italic == rb.italic
        and getattr(ra, "color", None) == getattr(rb, "color", None)
    )


def _first_word_width(line: Line) -> float:
    """The width of a line's first word, from its own advance."""
    text = line.text
    n = len(text.split()[0]) if text.split() else 1
    per_char = (line.bbox[2] - line.bbox[0]) / max(len(text), 1)
    return per_char * (n + 1)


def column_bands(
    lines: list[Line], base: float, opaque: set[int], cuts: list[float] = ()
) -> list[Band]:
    """Split a selection into bands of rows: laid out in columns, or flowing.

    `opaque` holds ids of lines already claimed by a drawn table; a row holding
    one is never part of a column band. `cuts` are the y of drawn rules that
    cross the region: a section rule closes a band the way a full-width line
    does, or the I-20's SCHOOL INFORMATION section runs into the one above.
    """
    rows = visual_rows(lines)
    if not rows:
        return []
    left = min(l.bbox[0] for l in lines)
    right = max(l.bbox[2] for l in lines)
    min_corridor = MIN_CORRIDOR_EMS * base
    cuts = sorted(cuts)

    def cut_between(a: float, b: float) -> bool:
        # A hair of tolerance: a row's box overlaps the rule under it by its
        # descenders, and a rule two points inside a row is still between rows.
        return any(a - 2.0 < y < b + 2.0 for y in cuts)

    def internal(intervals):
        return [(a, b) for a, b in intervals if b - a >= min_corridor and a > left and b < right]

    bands: list[Band] = []
    flow: list[Row] = []
    i = 0
    while i < len(rows):
        row = rows[i]
        crossing = any(id(l) in opaque for l in row.lines)
        corridors = [] if crossing else internal(_free(row, left, right))
        if not corridors:
            flow.append(row)
            i += 1
            continue
        # A candidate band: extend while some corridor stays open.
        j = i + 1
        band_rows = [row]
        while j < len(rows):
            nxt = rows[j]
            if any(id(l) in opaque for l in nxt.lines):
                break
            # A region is contiguous: a gap of more than a line and a half is
            # the end of it, however neatly the next row would have fitted a
            # column (a section heading under the syllabus's contact block).
            prev = band_rows[-1]
            if nxt.top - prev.bottom > 1.5 * max(prev.bottom - prev.top, 1.0):
                break
            if cut_between(prev.bottom, nxt.top):
                break
            # A row that begins left of everything in the region so far is
            # outdented from it -- the bullet under the syllabus's weights
            # block -- and belongs to what follows.
            region_left = min(l.bbox[0] for r in band_rows for l in r.lines)
            if min(l.bbox[0] for l in nxt.lines) < region_left - base:
                break
            kept = internal(_intersect(corridors, _free(nxt, left, right)))
            if not kept:
                break
            corridors = kept
            band_rows.append(nxt)
            j += 1
        # A stack may open with a line that has nothing beside it yet
        # ("INSTRUCTOR: Jane Harper" above "EMAIL: ... | TAs:"). Rows directly
        # above that sit inside one column and touch the band belong to it.
        while flow and not any(id(l) in opaque for l in flow[-1].lines):
            above = flow[-1]
            gap = band_rows[0].top - above.bottom
            height = above.bottom - above.top
            if gap > 1.5 * max(height, 1.0) or cut_between(above.bottom, band_rows[0].top):
                break
            region_left = min(l.bbox[0] for r in band_rows for l in r.lines)
            if min(l.bbox[0] for l in above.lines) < region_left - base:
                break
            # Narrowing a corridor is not crossing it -- the same standard the
            # band grows downward by. Demanding the corridors unchanged left the
            # CXO brief's "QUICK" (4pt wider than the "WIN" under it) and the
            # heading above both outside the callout's badge-and-text band.
            kept = internal(_intersect(corridors, _free(above, left, right)))
            if len(kept) != len(corridors) or any(
                (k1 - k0) < (c1 - c0) - base
                for (k0, k1), (c0, c1) in zip(kept, corridors)
            ):
                # Narrowed by more than an em is crossed: the I-20's "endorsement
                # is valid for one year." ran into the first corridor of the
                # signature strip under it and was pulled into its first cell.
                break
            corridors = kept
            band_rows.insert(0, flow.pop())
        # The region's own extent, not the selection's: the units list sits
        # 22pt in from the body and stops short of the margin, and a table
        # opens where its columns open.
        band_left = min(l.bbox[0] for r in band_rows for l in r.lines)
        band_right = max(l.bbox[2] for r in band_rows for l in r.lines)
        boundaries = [band_left] + [(a + b) / 2 for a, b in corridors] + [band_right]
        both = sum(
            1 for r in band_rows
            if len({_column_of((l.bbox[0] + l.bbox[2]) / 2, boundaries) for l in r.lines}) > 1
        )
        if len(band_rows) >= 2 and both >= 1 and _is_stack(band_rows, boundaries, base):
            if flow:
                bands.append(Band("flow", flow))
                flow = []
            bands.append(Band("columns", band_rows, boundaries))
        else:
            flow.extend(band_rows)
        i = j
    if flow:
        bands.append(Band("flow", flow))
    return bands


def _widest_word(line: Line) -> float:
    """The widest word of a line, from the line's own average advance."""
    words = line.text.split()
    if not words:
        return 0.0
    per_char = (line.bbox[2] - line.bbox[0]) / max(len(line.text), 1)
    return per_char * max(len(w) for w in words)


def _fits_destination(cells, boundaries: list[float], span: float, left: float = 0.0) -> bool:
    """Whether every column's widest *word* fits its share of the body.

    A word, not a piece: prose re-wraps inside its column and only a word
    that cannot fit breaks it; a label like "Primary Customer ID" squeezed
    into 41pt breaks on "Customer".
    """
    if span <= 0:
        return False
    # The table is emitted at its own width in points, indented to where the
    # region begins, and only squeezed where that would run past the body --
    # so a column keeps its measured width unless the region does not fit.
    region = boundaries[-1] - boundaries[0]
    room = max(DEST_BODY_PT - (boundaries[0] - left), 1.0)
    scale = min(1.0, room / max(region, 1.0))
    for k, cell in enumerate(cells):
        if not cell:
            continue
        widest = max(_widest_word(l) for l in cell) + _cell_padding(k, len(cells))
        given = (boundaries[k + 1] - boundaries[k]) * scale
        if widest > given:
            return False
    return True


# The padding Google Docs charges a pasted cell on each edge not stated zero
# (see `_edge_padding`): the outer edges of a layout table are stated, the
# interior ones are not.
DOCS_CELL_PAD = 5.0


def _cell_padding(k: int, ncols: int) -> float:
    return DOCS_CELL_PAD * ((0 if k == 0 else 1) + (0 if k == ncols - 1 else 1))


def _fit_padding(cells, boundaries: list[float], base: float = 10.0) -> list[float]:
    """Widen a column whose widest word plus the destination's cell padding
    would not fit its measured share, at the expense of the column beside it.

    The boundaries are corridor midpoints, so a narrow badge column gets half
    a corridor of slack and Docs then takes 5pt of it on each interior edge:
    "STRUCTURAL" -- 46.5pt of bold small capitals in a 52pt column -- broke
    as "STRUCTURA / L". A column is widened only as far as its neighbour can
    give without breaking its own widest word.
    """
    b = list(boundaries)
    n = len(cells)
    for k in range(n - 1):
        if not cells[k]:
            continue
        # Half an em of slack: the word's width is estimated from the line's
        # average advance, and bold capitals run wider than that.
        need = max(_widest_word(l) for l in cells[k]) + _cell_padding(k, n) + 0.5 * base
        have = b[k + 1] - b[k]
        if have >= need:
            continue
        neighbour_need = (
            (max(_widest_word(l) for l in cells[k + 1]) + _cell_padding(k + 1, n) + 0.5 * base)
            if cells[k + 1]
            else 0.0
        )
        spare = (b[k + 2] - b[k + 1]) - neighbour_need
        shift = min(need - have, max(spare, 0.0))
        b[k + 1] += shift
    return b


def analyse_columns(
    lines: list[Line],
    rules=None,
    marks=None,
    bands=(),
    page_depths: dict[int, int] | None = None,
) -> Analysis:
    """`analyse()`, with side-by-side stacks laid out as columns first."""
    result = Analysis()
    lines = [l for l in lines if l.runs]
    if not lines:
        return result
    base = body_size(lines)
    lines = reading_order(lines, base)
    # A drawn grid is the structure and is read by `analyse`; its lines only
    # need keeping out of a column band here.
    confirmed = find_ruled_tables(lines, rules, base, bands)
    opaque = {id(l) for c in confirmed for r in c.rows for l in r}
    # ...and a grid the candidate finder reads off visible rules, which
    # `analyse` will confirm the same way. Both are drawn tables.
    remaining = [l for l in lines if id(l) not in opaque]
    for c in find_candidates(remaining, rules, base):
        if c.ruled:
            opaque |= {id(l) for r in c.rows for l in r}
    # A rule drawn across most of the region separates what is above it from
    # what is below, whatever the columns on either side.
    left = min(l.bbox[0] for l in lines)
    right = max(l.bbox[2] for l in lines)
    cuts = [
        y for y, x0, x1 in (rules.horizontal if rules else [])
        if x1 - x0 >= 0.5 * (right - left)
    ]

    for band in column_bands(lines, base, opaque, cuts):
        if band.kind == "flow":
            sub = analyse(band.lines, rules, marks, bands, page_depths=page_depths)
            # Rules are restored once, over the whole, below: a band's own
            # pass cannot see a rule between itself and a column region.
            result.blocks.extend(b for b in sub.blocks if not isinstance(b, Divider))
            result.warnings.extend(sub.warnings)
            result.ambiguous.extend(sub.ambiguous)
            continue
        b = band.boundaries
        ncols = len(b) - 1
        cells: list[list[Line]] = [[] for _ in range(ncols)]
        for l in band.lines:
            cells[_column_of((l.bbox[0] + l.bbox[2]) / 2, b)].append(l)
        b = _fit_padding(cells, b, base)
        if not _fits_destination(cells, b, right - left, left):
            sub = analyse(band.lines, rules, marks, bands, page_depths=page_depths)
            result.blocks.extend(x for x in sub.blocks if not isinstance(x, Divider))
            result.warnings.extend(sub.warnings)
            result.ambiguous.extend(sub.ambiguous)
            result.warnings.append(
                f"region at y={band.rows[0].top:.0f} has {ncols} columns but its "
                "widest piece would not fit the destination's column; kept as rows"
            )
            continue
        # In reading order, not by box top: an italic piece on the same
        # baseline as its label has a different top and sorted above it.
        cells = [reading_order(cell, base) if cell else cell for cell in cells]
        width = b[-1] - b[0]
        top = min(l.bbox[1] for l in band.lines)
        bottom = max(l.bbox[3] for l in band.lines)
        result.blocks.append(
            Table(
                cells=[cells],
                header_rows=0,
                confidence=1.0,
                method="columns",
                bbox=(b[0], top, b[-1], bottom),
                widths=[(b[k + 1] - b[k]) / width * 100.0 for k in range(ncols)],
                marks=list(marks or []),
            )
        )
        result.warnings.append(
            f"region at y={top:.0f} laid out as {ncols} columns of independent text"
        )
    result.blocks = _insert_dividers(result.blocks, rules)
    return result
