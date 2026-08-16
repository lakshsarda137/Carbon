"""Where the user dragged, in the document's own coordinates.

The historical design error is asking the application *what* was selected. It
answers with a string, and the string is the application's own reading of the
page: reordered, sometimes missing the glyphs it could not order, sometimes
merging pages. Everything downstream then exists to find that string back in the
file — four rungs of exact, anchored, approximate and by-content matching — and
every "wrong order", "missing block", "extra block" and "could not be located"
failure has come out of that search rather than out of the file.

The file never needed searching. It stores every glyph at an exact position. The
only thing the application is genuinely needed for is *which part of the page the
user pointed at*, and that is a question about geometry, not about text:

* a drag is a mouse-down and a mouse-up, in screen points, which the daemon's
  event tap already sees;
* Preview's `AXPage` exposes `AXFrame` — that page's exact rectangle on screen;
* the two together give the drag's endpoints in the page's own coordinate space,
  and everything between them follows from our own reading order.

Nothing is compared. Nothing is approximate. A glyph the application could not
order is inside the region or it is not.

Keyboard and ⌘A selections have no drag, so text matching stays — as the
fallback it should always have been rather than the primary path.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# A drag older than this was not the gesture that made the selection in front of
# us. The user may have dragged, scrolled, clicked elsewhere and then pressed
# the hotkey; the stale endpoints would name a region nobody selected.
DRAG_MAX_AGE = 90.0
# Two points this close are a click, not a drag, and a click selects nothing.
DRAG_MIN_TRAVEL = 3.0


@dataclass
class Drag:
    """A completed drag, in screen points, with the pages it was made over.

    `frames` maps a page's index within the window to its rectangle on screen,
    as the application reports it. Screen space and the AX frames share an
    origin and a direction, and a PDF page as MuPDF presents it also runs y
    downwards from the top left, so the mapping between them is a scale and a
    translation with no flip anywhere.
    """

    start: tuple[float, float]
    end: tuple[float, float]
    at: float = 0.0
    frames: dict[int, tuple[float, float, float, float]] = field(
        default_factory=dict
    )

    @property
    def travelled(self) -> float:
        return max(
            abs(self.end[0] - self.start[0]), abs(self.end[1] - self.start[1])
        )

    def usable(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return (
            bool(self.frames)
            and self.travelled >= DRAG_MIN_TRAVEL
            and now - self.at <= DRAG_MAX_AGE
        )


# ---------------------------------------------------------------------------
# Screen space -> page space
# ---------------------------------------------------------------------------


def page_at(drag: Drag, point: tuple[float, float]) -> int | None:
    """Which page a screen point lies on, or the nearest one to it.

    A drag routinely starts or ends in the margin beside a page rather than on
    it -- that is how anyone selects a first or last line -- so a point outside
    every frame is attributed to the frame it is closest to vertically, which is
    the page the user was working in.
    """
    if not drag.frames:
        return None
    for index, (x, y, w, h) in drag.frames.items():
        if x <= point[0] <= x + w and y <= point[1] <= y + h:
            return index

    def distance(item) -> float:
        _, (x, y, w, h) = item
        dy = max(y - point[1], point[1] - (y + h), 0.0)
        dx = max(x - point[0], point[0] - (x + w), 0.0)
        return dy * 1000.0 + dx  # vertical distance decides; x only breaks ties

    return min(drag.frames.items(), key=distance)[0]


def to_page(
    drag: Drag, point: tuple[float, float], index: int, width: float, height: float
) -> tuple[float, float] | None:
    """A screen point in the coordinates of the page it was made over."""
    frame = drag.frames.get(index)
    if not frame:
        return None
    x, y, w, h = frame
    if w <= 0 or h <= 0:
        return None
    return ((point[0] - x) / w * width, (point[1] - y) / h * height)


# ---------------------------------------------------------------------------
# Page space -> a caret
# ---------------------------------------------------------------------------


def _lines_of(index) -> list[dict]:
    """The index's runs grouped into the lines it ordered them into.

    Each entry carries the line's box and the span of raw characters it owns, so
    a point can be turned into an offset into exactly the string `slice_runs`
    is indexed by.
    """
    lines: list[dict] = []
    offset = 0
    for run in index.runs:
        if lines and run.line_no == lines[-1]["line_no"]:
            line = lines[-1]
            line["x0"] = min(line["x0"], run.x0)
            line["y0"] = min(line["y0"], run.y0)
            line["x1"] = max(line["x1"], run.x1)
            line["y1"] = max(line["y1"], run.y1)
        else:
            line = {
                "line_no": run.line_no, "runs": [], "start": offset,
                "x0": run.x0, "y0": run.y0, "x1": run.x1, "y1": run.y1,
            }
            lines.append(line)
        line["runs"].append((run, offset))
        offset += len(run.text)
        line["end"] = offset
    return lines


def _offset_in(line: dict, x: float) -> int:
    """The character boundary in `line` nearest the horizontal position `x`."""
    if x <= line["x0"]:
        return line["start"]
    if x >= line["x1"]:
        return line["end"]
    for run, start in line["runs"]:
        if run.x0 <= x <= run.x1 and run.x1 > run.x0 and run.text:
            # Proportional within the run: the same approximation of glyph
            # advances `slice_runs` already makes for a partial run, and it is
            # only ever used to choose a boundary, never to alter a character.
            share = (x - run.x0) / (run.x1 - run.x0)
            return start + round(share * len(run.text))
        if run.x0 > x:
            return start
    return line["end"]


def caret(index, point: tuple[float, float], *, opening: bool) -> int:
    """Turn a point in page space into an offset into `index.raw`.

    `opening` distinguishes the two ends of a drag where the point falls in the
    white *between* lines, which is most of a page: the start of a selection
    belongs to the line below the gap and its end to the line above, so a drag
    that begins in the margin above a paragraph takes the whole paragraph.
    """
    lines = _lines_of(index)
    if not lines:
        return 0
    x, y = point

    band = [line for line in lines if line["y0"] - 0.5 <= y <= line["y1"] + 0.5]
    if band:
        # Several lines share a band whenever a page has columns. The one the
        # point is actually in is the one whose own extent holds it; failing
        # that, the nearest horizontally.
        line = min(
            band,
            key=lambda l: 0.0 if l["x0"] <= x <= l["x1"]
            else min(abs(l["x0"] - x), abs(l["x1"] - x)),
        )
        return _offset_in(line, x)

    below = [line for line in lines if line["y0"] > y]
    above = [line for line in lines if line["y1"] < y]
    # The extreme *offset*, not the offset of the extreme line. Reading order
    # and vertical position need not agree, and where they do not, taking the
    # lowest line's end silently drops whatever the ordering put after it.
    # Measured on the Singapore arrival card: the last row is a question and a
    # short answer set out to the right, the answer's box ends 0.9pt higher, so
    # a drag ending below the card closed at the question's end -- offset 903 of
    # 905 -- and the "NO" never travelled. A whole-page capture kept it, which
    # is why nothing before now had seen it.
    if opening:
        if below:
            return min(l["start"] for l in below)
        return max(l["end"] for l in above) if above else 0
    if above:
        return max(l["end"] for l in above)
    return min(l["start"] for l in below) if below else 0


# ---------------------------------------------------------------------------
# The whole answer
# ---------------------------------------------------------------------------


def spans(drag: Drag, doc, index_for) -> dict[int, tuple[int, int]]:
    """The character range of `doc` the drag covers, per page.

    `index_for(pageno)` returns that page's `PageIndex` in reading order. A
    selection is not a rectangle -- dragging from the middle of one line to the
    middle of another takes the whole of everything between them, which is what
    every text view does and what the user sees highlighted -- so the answer is
    a range in reading order whose two ends are measured rather than matched.
    """
    first = page_at(drag, drag.start)
    last = page_at(drag, drag.end)
    if first is None or last is None:
        return {}
    if first > last or (first == last and _reversed(drag)):
        first, last = last, first
        head, tail = drag.end, drag.start
    else:
        head, tail = drag.start, drag.end

    out: dict[int, tuple[int, int]] = {}
    for pageno in range(first, last + 1):
        if pageno >= doc.page_count:
            break
        index = index_for(pageno)
        if not index.raw:
            continue
        rect = doc[pageno].rect
        start = 0
        end = len(index.raw)
        if pageno == first:
            point = to_page(drag, head, pageno, rect.width, rect.height)
            if point is not None:
                start = caret(index, point, opening=True)
        if pageno == last:
            point = to_page(drag, tail, pageno, rect.width, rect.height)
            if point is not None:
                end = caret(index, point, opening=False)
        if end > start:
            out[pageno] = (start, end)
    return out


def x_range(drag: Drag, pageno: int, width: float, height: float):
    """The horizontal extent the drag itself covered, in page coordinates."""
    ends = [
        to_page(drag, point, pageno, width, height)
        for point in (drag.start, drag.end)
    ]
    ends = [p for p in ends if p is not None]
    if not ends:
        return None
    return (min(p[0] for p in ends), max(p[0] for p in ends))


def confine_to_column(runs: list, x0: float, x1: float) -> list:
    """Drop the column the drag never entered.

    `_side_by_side` already knows how to find a corridor, and its own docstring
    names this failure: without it "the customer's name lands between Due Date
    and Taxes". It never fired on the remittance stub because it was asked of
    the whole page, where the invoice above the perforation spans both columns
    and there is no corridor to find. A corridor is a property of a *region* —
    and the drag is exactly that region, which is the thing string matching
    could never supply.

    The split is applied only when the drag began and ended on the same side of
    the corridor. A drag that crosses it wanted both sides, and a rectangle was
    never the model: dragging from the middle of one line to the middle of
    another takes everything between, which is why the horizontal extent alone
    can decide nothing.
    """
    from .evidence import group_lines
    from .structure import _side_by_side, body_size

    lines = group_lines(runs)
    if len(lines) < 4:
        return runs
    # One line is enough on a side here. `_side_by_side`'s usual minimum of
    # four is standing in for evidence that two groups really are separate
    # blocks, and the drag *is* that evidence -- the pointer went down one side
    # and never crossed. Its other guards all still apply, and they are the ones
    # that matter: a gap wide enough to be a corridor, nothing crossing it, and
    # almost no shared baselines. That last one is what keeps this from eating
    # the next column of a table, whose cells share a row by definition.
    region = _side_by_side(lines, body_size(lines), min_lines=1)
    if region is None:
        return runs
    cut, y0, y1 = region

    on_left = x1 <= cut
    if not on_left and x0 < cut:
        return runs  # the drag crossed the corridor: it wanted both sides

    # The side being dropped must be a column, not the tails of rows. On a
    # syllabus the corridor sat between a five-column grade scale and its last
    # column, and the "column" the pointer never entered was `F [0, 60)` and
    # the end of one sentence -- each on a row the near side also occupies.
    # Dropping them lost eleven characters of a selection that had nothing
    # two-column about it. The remittance stub's far column is two rows too,
    # and neither shares a baseline with anything beside it.
    inside = [l for l in lines if l.bbox[3] > y0 and l.bbox[1] < y1]
    near = [l for l in inside if (((l.bbox[0] + l.bbox[2]) / 2.0) <= cut) == on_left]
    far = [l for l in inside if l not in near]

    def beside(l) -> bool:
        return any(min(l.bbox[3], n.bbox[3]) - max(l.bbox[1], n.bbox[1])
                   > 0.5 * min(l.bbox[3] - l.bbox[1], n.bbox[3] - n.bbox[1])
                   for n in near)

    if far and sum(1 for l in far if beside(l)) >= 0.5 * len(far):
        return runs

    keep = []
    for run in runs:
        # Outside the corridor's own clear range there are no two sides to
        # choose between -- a heading above the pair belongs to neither.
        if run.y1 < y0 or run.y0 > y1:
            keep.append(run)
            continue
        if (((run.x0 + run.x1) / 2.0) <= cut) == on_left:
            keep.append(run)
    return keep or runs


def _reversed(drag: Drag) -> bool:
    """Whether the drag was made upwards, so its end is the selection's start."""
    (_, y0), (_, y1) = drag.start, drag.end
    if abs(y1 - y0) > 2.0:
        return y1 < y0
    return drag.end[0] < drag.start[0]
