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
class Opaque:
    """The lines of one drawn table, and the table's horizontal extent.

    For finding corridors a drawn table is one solid piece as wide as itself:
    the white between its own columns is inside it and never a corridor, and
    the white beside it is. So a table alone on its rows forms no band, and a
    table with a column of prose beside it (the CXO brief's TAT table) forms
    exactly one -- table on one side, prose on the other.
    """

    ids: set[int]
    x0: float
    x1: float


@dataclass
class Band:
    kind: str  # "columns" | "rows" | "flow"
    rows: list[Row]
    boundaries: list[float] = field(default_factory=list)  # kind == columns
    # (the drawn table one column holds whole, which side) -- see `_table_beside`
    beside: tuple[Opaque, int] | None = None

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


def _spans(row: Row, solid: dict[int, Opaque]) -> list[tuple[float, float]]:
    """A row's pieces, a drawn table's lines widened to the whole table."""
    return sorted(
        (solid[id(l)].x0, solid[id(l)].x1) if id(l) in solid else (l.bbox[0], l.bbox[2])
        for l in row.lines
    )


def _free(
    row: Row, left: float, right: float, solid: dict[int, Opaque] | None = None
) -> list[tuple[float, float]]:
    """The white of a row between `left` and `right`, as intervals."""
    out = []
    cursor = left
    for x0, x1 in (_spans(row, solid) if solid else row.spans):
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


def _per_row(rows: list[Row], boundaries: list[float]) -> list[list[list[Line]]]:
    ncols = len(boundaries) - 1
    per_row = []
    for r in rows:
        cols = [[] for _ in range(ncols)]
        for l in r.lines:
            cols[_column_of((l.bbox[0] + l.bbox[2]) / 2, boundaries)].append(l)
        per_row.append(cols)
    return per_row


def _is_stack(rows: list[Row], boundaries: list[float], base: float) -> str:
    """How the band reads -- see the module docstring.

    "" -- pairs, left to the tab-stop path. "stack" -- a side has a flow of
    its own: a row with text on the right only. "wrap" -- a line continues
    the line above it inside its column; the same verdict, unless every row
    is level across the gap (`_level`), which a real wrap cannot be -- a
    continuation line has nothing beside it. `column_bands` lays a level
    "wrap" band out **in rows**: the chemistry syllabus's two exam cards were
    two stacks whose sides drifted, and a table of pairs at the measured
    widths keeps them level.
    """
    ncols = len(boundaries) - 1
    per_row = _per_row(rows, boundaries)
    if _not_a_layout(rows, per_row, ncols):
        return ""
    # A row with nothing in the first column and something further right.
    for cols in per_row:
        if not cols[0] and any(cols[1:]):
            return "stack"
    # A line continuing the line above it inside a left-aligned column: the
    # line above ran to the column's boundary -- close enough that the next
    # line's first word would not have fitted after it. Not "reaches the
    # widest line in the column": the widest line is flush with that by
    # construction, and "Co-Founder" under "Checkmate" read as a wrap.
    # A continuation with nothing beside it (the arrival card's two-line
    # questions, answered once each) is a real wrap and a stack; one that
    # sits on a level row with a partner across the gap is the column's own
    # longest line reaching its own edge -- pairs, not a stack.
    lonely = {
        id(l)
        for cols in per_row
        if sum(1 for c in cols if c) == 1
        for c in cols
        for l in c
    }
    verdict = ""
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
                if id(first) in lonely:
                    return "stack"
                verdict = "wrap"
    return verdict


def _level(per_row: list) -> bool:
    """Whether every row holding text on more than one side is level: each
    line on one side shares its vertical band with a line on another side.

    Needs two such rows -- one shared row is what any pair of neighbours has.
    """
    both = 0
    for cols in per_row:
        sides = [c for c in cols if c]
        if len(sides) < 2:
            continue
        both += 1
        for k, side in enumerate(sides):
            others = [l for j, o in enumerate(sides) if j != k for l in o]
            for line in side:
                if not any(_share_band(line, o) for o in others):
                    return False
    return both >= 2


def _share_band(a: Line, b: Line) -> bool:
    overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    shorter = min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
    return shorter > 0 and overlap > 0.5 * shorter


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


def _table_beside(band_rows: list[Row], boundaries: list[float], solid: dict[int, Opaque]):
    """The one drawn table a two-column band holds whole in one column, with
    nothing drawn in the other -- or None.

    A drawn table's lines may join a band only in that shape: two tables side
    by side, or a table plus loose lines in one column, are left to the flow,
    where `analyse` reads them exactly as it always has.
    """
    if len(boundaries) != 3:
        return None
    cols: list[list[Line]] = [[], []]
    for r in band_rows:
        for l in r.lines:
            cols[_column_of((l.bbox[0] + l.bbox[2]) / 2, boundaries)].append(l)
    # The table on the left, the text on the right -- the one shape emitted
    # (`_beside_table` writes the text cell after the drawn columns). A table
    # on the right of a two-column journal page's last lines is not it, and
    # taking that band apart moved a paragraph break the old flow got right.
    ids = {id(l) for l in cols[0]}
    drawn = {id(l) for l in cols[0] if id(l) in solid}
    if not drawn:
        return None
    table = solid[next(iter(drawn))]
    other = {id(l) for l in cols[1]}
    if ids == table.ids and cols[1] and not any(i in solid for i in other):
        return table, 0
    return None


def column_bands(
    lines: list[Line],
    base: float,
    opaque: set[int] | list[Opaque],
    cuts: list[float] = (),
) -> list[Band]:
    """Split a selection into bands of rows: laid out in columns, or flowing.

    `opaque` holds the lines already claimed by drawn tables, each table with
    its extent (`Opaque`); a table is one solid piece for the corridor test,
    and joins a band only as the whole of one column with prose in the other
    (`_table_beside`). `cuts` are the y of drawn rules that cross the region:
    a section rule closes a band the way a full-width line does, or the I-20's
    SCHOOL INFORMATION section runs into the one above.
    """
    rows = visual_rows(lines)
    if not rows:
        return []
    left = min(l.bbox[0] for l in lines)
    right = max(l.bbox[2] for l in lines)
    min_corridor = MIN_CORRIDOR_EMS * base
    cuts = sorted(cuts)
    if isinstance(opaque, set):
        # Ids alone: keep every such line out of any band, as before.
        solid = {i: Opaque({i}, left, right) for i in opaque}
    else:
        solid = {i: o for o in opaque for i in o.ids}
    opaque = set(solid)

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
        corridors = internal(_free(row, left, right, solid))
        if not corridors:
            flow.append(row)
            i += 1
            continue
        # A band opening on a drawn table's row may hold that table; one
        # opening on loose text never takes a drawn row -- so every band that
        # holds no table is collected exactly as before tables could join one.
        opens_drawn = any(id(l) in opaque for l in row.lines)
        own = solid[next(id(l) for l in row.lines if id(l) in opaque)] if opens_drawn else None

        def own_row(r: Row) -> bool:
            # A row that is nothing but the band's own table -- its rows above
            # the first line of text beside it, or below the last -- belongs
            # to the band whatever the corridor test says: with the table one
            # solid piece such a row has no corridor at all, and a drag from
            # mid-table (or prose shorter than the table) would lose the rows
            # the text does not reach.
            return own is not None and all(id(l) in own.ids for l in r.lines)

        # A candidate band: extend while some corridor stays open.
        j = i + 1
        band_rows = [row]
        while j < len(rows):
            nxt = rows[j]
            if own_row(nxt):
                band_rows.append(nxt)
                j += 1
                continue
            if not opens_drawn and any(id(l) in opaque for l in nxt.lines):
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
            region_left = min(x0 for r in band_rows for x0, _ in _spans(r, solid))
            if _spans(nxt, solid)[0][0] < region_left - base:
                break
            kept = internal(_intersect(corridors, _free(nxt, left, right, solid)))
            if not kept:
                break
            corridors = kept
            band_rows.append(nxt)
            j += 1
        def bounds(rows_: list[Row], corridors_) -> list[float]:
            # The region's own extent, not the selection's: the units list
            # sits 22pt in from the body and stops short of the margin, and a
            # table opens where its columns open.
            band_left = min(l.bbox[0] for r in rows_ for l in r.lines)
            band_right = max(l.bbox[2] for r in rows_ for l in r.lines)
            return [band_left] + [(a + b) / 2 for a, b in corridors_] + [band_right]

        # A stack may open with a line that has nothing beside it yet
        # ("INSTRUCTOR: Jane Harper" above "EMAIL: ... | TAs:"). Rows directly
        # above that sit inside one column and touch the band belong to it.
        taken = 0
        while flow:
            above = flow[-1]
            if own_row(above):
                band_rows.insert(0, flow.pop())
                taken += 1
                continue
            if any(id(l) in opaque for l in above.lines):
                break
            gap = band_rows[0].top - above.bottom
            height = above.bottom - above.top
            if gap > 1.5 * max(height, 1.0) or cut_between(above.bottom, band_rows[0].top):
                break
            region_left = min(x0 for r in band_rows for x0, _ in _spans(r, solid))
            if _spans(above, solid)[0][0] < region_left - base:
                break
            # Narrowing a corridor is not crossing it -- the same standard the
            # band grows downward by. Demanding the corridors unchanged left the
            # CXO brief's "QUICK" (4pt wider than the "WIN" under it) and the
            # heading above both outside the callout's badge-and-text band.
            kept = internal(_intersect(corridors, _free(above, left, right, solid)))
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
            taken += 1
        boundaries = bounds(band_rows, corridors)
        both = sum(
            1 for r in band_rows
            if len({_column_of((l.bbox[0] + l.bbox[2]) / 2, boundaries) for l in r.lines}) > 1
        )
        beside = _table_beside(band_rows, boundaries, solid) if opens_drawn else None
        verdict = _is_stack(band_rows, boundaries, base) if len(band_rows) >= 2 and both >= 1 else ""
        stack = bool(verdict)
        if verdict == "wrap" and beside is None:
            per_row = _per_row(band_rows, boundaries)
            if _level(per_row):
                # Level rows refute the wrap: lay the band out in rows. A
                # one-sided row is not a pair -- "content." above the cards,
                # the "Practical assessment" heading and its intro between
                # two sets of cards -- and flows between the tables exactly
                # as the tab-stop path treats a lone line between stop rows.
                run: list[Row] = []
                for r, cols in zip(band_rows, per_row):
                    if sum(1 for c in cols if c) > 1:
                        run.append(r)
                        continue
                    if len(run) >= 2:
                        if flow:
                            bands.append(Band("flow", flow))
                        bands.append(Band("rows", run, boundaries))
                        flow = []
                    else:
                        flow.extend(run)
                    run = []
                    flow.append(r)
                if len(run) >= 2:
                    if flow:
                        bands.append(Band("flow", flow))
                    bands.append(Band("rows", run, boundaries))
                    flow = []
                else:
                    flow.extend(run)
                i = j
                continue
        if opens_drawn and (beside is None or not stack):
            # A drawn table in any other shape stays in the flow, exactly as
            # every drawn table did before tables could join a band at all:
            # put the rows taken from above back, consume only the table's own
            # row, and let every row under it open a band of its own exactly
            # as it could before.
            flow.extend(band_rows[:taken])
            flow.append(row)
            i += 1
            continue
        if stack:
            if flow:
                bands.append(Band("flow", flow))
                flow = []
            bands.append(Band("columns", band_rows, boundaries, beside))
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


def _beside_table(band, cells, rules, marks, bands, page_depths, left) -> Table | None:
    """The drawn table of a band, with the other column's text set beside it.

    The table is read by `analyse` exactly as it would be on its own -- header
    row, merged rows, drawn column shares -- and must come back as one table
    and nothing else. The text beside it must fit the width left of the body
    once the table has its share, else the band keeps the flow.
    """
    _, side = band.beside
    table_lines, prose = cells[side], cells[1 - side]
    if side != 0 or not prose:
        # Text to the left of a table: not seen yet, and the extra cell is
        # emitted after the drawn columns, so only the right side is claimed.
        return None
    sub = analyse(table_lines, rules, marks, bands, page_depths=page_depths)
    blocks = [x for x in sub.blocks if not isinstance(x, Divider)]
    if len(blocks) != 1 or not isinstance(blocks[0], Table):
        return None
    t = blocks[0]
    right = max(l.bbox[2] for l in prose)
    x0 = min(l.bbox[0] for l in prose)
    if not (t.bbox[2] < x0 and right > t.bbox[2]):
        return None
    # The whole region is squeezed into the body if wider than it; the text
    # column gets what is left after the table's drawn width, less the white
    # the page leaves between them and the padding Docs adds.
    whole = right - t.bbox[0]
    room = max(DEST_BODY_PT - max(t.bbox[0] - left, 0.0), 1.0)
    scale = min(1.0, room / max(whole, 1.0))
    given = (right - x0) * scale - DOCS_CELL_PAD
    if max(_widest_word(l) for l in prose) > given:
        return None
    t.beside = reading_order(prose, body_size(prose))
    t.beside_x0 = x0
    t.beside_right = right
    t.bbox = (t.bbox[0], min(t.bbox[1], min(l.bbox[1] for l in prose)), t.bbox[2],
              max(t.bbox[3], max(l.bbox[3] for l in prose)))
    return t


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
    opaque = [
        Opaque({id(l) for r in c.rows for l in r}, c.bbox[0], c.bbox[2]) for c in confirmed
    ]
    # ...and a grid the candidate finder reads off visible rules, which
    # `analyse` will confirm the same way. Both are drawn tables.
    claimed = {i for o in opaque for i in o.ids}
    remaining = [l for l in lines if id(l) not in claimed]
    for c in find_candidates(remaining, rules, base):
        if c.ruled:
            opaque.append(
                Opaque({id(l) for r in c.rows for l in r}, c.bbox[0], c.bbox[2])
            )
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
        if band.kind == "rows":
            b = _fit_padding(cells, b, base)
            if _fits_destination(cells, b, right - left, left):
                grid = _per_row(band.rows, b)
                width = b[-1] - b[0]
                top = min(l.bbox[1] for l in band.lines)
                bottom = max(l.bbox[3] for l in band.lines)
                result.blocks.append(
                    Table(
                        cells=[[reading_order(c, base) if c else c for c in row] for row in grid],
                        header_rows=0,
                        confidence=1.0,
                        method="rows",
                        bbox=(b[0], top, b[-1], bottom),
                        widths=[(b[k + 1] - b[k]) / width * 100.0 for k in range(ncols)],
                        marks=list(marks or []),
                    )
                )
                result.warnings.append(
                    f"region at y={top:.0f} laid out as {len(grid)} rows of {ncols} columns"
                )
                continue
            sub = analyse(band.lines, rules, marks, bands, page_depths=page_depths)
            result.blocks.extend(x for x in sub.blocks if not isinstance(x, Divider))
            result.warnings.extend(sub.warnings)
            result.ambiguous.extend(sub.ambiguous)
            result.warnings.append(
                f"region at y={band.rows[0].top:.0f} has {ncols} columns but its "
                "widest piece would not fit the destination's column; kept as rows"
            )
            continue
        if band.beside is not None:
            table = _beside_table(band, cells, rules, marks, bands, page_depths, left)
            if table is not None:
                result.blocks.append(table)
                result.warnings.append(
                    f"region at y={band.rows[0].top:.0f}: a drawn table with a "
                    "column of text beside it"
                )
                continue
            sub = analyse(band.lines, rules, marks, bands, page_depths=page_depths)
            result.blocks.extend(x for x in sub.blocks if not isinstance(x, Divider))
            result.warnings.extend(sub.warnings)
            result.ambiguous.extend(sub.ambiguous)
            continue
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
