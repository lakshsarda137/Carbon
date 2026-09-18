"""Merging the evidence layers into one result.

Each layer knows something the others do not. The application knows what is
selected; the file knows what it looks like. Reconstruction prefers, for every
individual attribute, whichever layer carries it at highest fidelity (FR-11), and
falls back rather than aborting when a layer is missing (FR-9).
"""

from __future__ import annotations

import difflib
import time
from collections import Counter
from dataclasses import dataclass, field

from .capture import Capture
from .config import SETTINGS
from . import geometry as _geometry
from . import emit as _emit
from . import glyphs as _glyphs
from .emit import (
    Rendered,
    Shading,
    render,
    render_grid,
    render_message,
    verify,
    verify_runs,
    verify_text,
)
from .model import Run, fold
from .structure import (
    ACCEPT_CONFIDENCE,
    Analysis,
    Divider,
    Table,
    analyse,
    arrange_boxes,
    body_size,
    promote,
)


def _page_list_depths(doc, pageno, lines, marks) -> dict[int, int]:
    """Every list item's nesting depth, measured on the whole page.

    Depth is measured here rather than on the capture because a drag begins where
    the reader wants it, not where the outline starts. The reported paste was a
    drag from "Duties and responsibilities of the Treasurer": the `5.` in front of
    it fell outside the selection, so within the capture its `a. b. c.` children
    had no ancestor at all and came out at the top level -- and a destination that
    styles a list by its level then numbers them `1. 2. 3.`, which is exactly what
    arrived. The page always has the `5.`.

    Same doctrine as `unreported_markers`: whether something happened to be
    selected must not decide what the things around it *are*. Nothing here is
    emitted -- the ancestors are read for their positions and discarded.

    Keyed on the top of an item's first line, rounded to a tenth of a point,
    because the capture's `Line` objects are built from sliced runs and are not
    the page's objects. A baseline is stable under slicing; a left edge is not,
    which is the whole reason this is needed.
    """
    from .evidence import extract_runs, group_lines
    from .structure import assign_list_depth, build_paragraphs

    if not lines:
        return {}
    # Computed even when the selection *is* the whole page. It looks redundant
    # there and is not: the seed comes from the page before, so a page that
    # opens mid-outline needs this exactly as much as a partial drag does. An
    # early return here left `e.` -- the first line of the constitution's page 6
    # -- flush left on a whole-page capture while its siblings on page 5 were
    # indented.
    page_lines = group_lines(extract_runs(doc, pageno))  # memoised per document
    blocks = build_paragraphs(page_lines, body_size(page_lines), marks)
    assign_list_depth(blocks, seed=_closing_stack(doc, pageno - 1))
    return {
        round(b.lines[0].bbox[1] * 10): b.level
        for b in blocks
        if getattr(b, "kind", "") == "listitem" and b.lines
    }


# How many pages back an outline may be chased. A list running over more than
# three pages without ever returning to its outermost level is not something the
# hotkey should pay for; the cost of one page is a text parse.
LIST_LOOKBACK_PAGES = 3


def _closing_stack(doc, pageno: int, remaining: int = LIST_LOOKBACK_PAGES) -> list[float]:
    """The list items still open where a page ends -- the next page's ancestors.

    A list does not stop at a page break. The constitution's `e.` is the first
    line of page 6 and the `7.` level that owns it is the last thing on page 5,
    so measured inside its own page it is the shallowest list item there and
    came out flush left, while the `c.` and `d.` it belongs beside stayed
    indented on the page before.

    Only walked when the page actually opens deeper than its own shallowest list
    item, which is the signal that a parent is missing; a page whose outline
    starts at its own top level answers from itself and costs nothing.
    """
    from .evidence import extract_runs, group_lines
    from .structure import LIST_INDENT_TOLERANCE, assign_list_depth, build_paragraphs

    if pageno < 0 or remaining <= 0 or pageno >= doc.page_count:
        return []
    lines = group_lines(extract_runs(doc, pageno))  # memoised per document
    if not lines:
        return []
    blocks = build_paragraphs(lines, body_size(lines), None)
    items = [b for b in blocks if getattr(b, "kind", "") == "listitem" and b.lines]
    if not items:
        return []

    seed: list[float] = []
    floor = min(b.lines[0].bbox[0] for b in items)
    if items[0].lines[0].bbox[0] > floor + LIST_INDENT_TOLERANCE:
        seed = _closing_stack(doc, pageno - 1, remaining - 1)
    return assign_list_depth(blocks, seed=seed)


def _page_frame(box, lines) -> bool:
    """A box holding nearly everything selected is a frame around the page,
    not a container of anything in it -- the arrival card's border, at 69.5%
    of its page, slips under `BOX_MAX_PAGE_FRACTION`."""
    if not lines:
        return False
    x0, y0, x1, y1 = box.bbox
    inside = sum(
        1 for l in lines
        if x0 <= (l.bbox[0] + l.bbox[2]) / 2 <= x1
        and y0 <= (l.bbox[1] + l.bbox[3]) / 2 <= y1
    )
    return inside >= 0.9 * len(lines)


def _box_covered(box, lines) -> bool:
    """Whether the selection actually takes in this box, not just a line of it.

    A drag of one paragraph from inside a box selects content, not the box;
    wrapping it in the border it happens to sit within would add structure the
    user did not take. The box travels only when the captured lines fill most
    of it.
    """
    x0, y0, x1, y1 = box.bbox
    mine = [
        l for l in lines
        if x0 <= (l.bbox[0] + l.bbox[2]) / 2 <= x1
        and y0 <= (l.bbox[1] + l.bbox[3]) / 2 <= y1
    ]
    if not mine:
        return False
    mx0 = min(l.bbox[0] for l in mine)
    my0 = min(l.bbox[1] for l in mine)
    mx1 = max(l.bbox[2] for l in mine)
    my1 = max(l.bbox[3] for l in mine)
    return (
        (mx1 - mx0) >= (x1 - x0) * 0.5 and (my1 - my0) >= (y1 - y0) * 0.5
    )


def _outside_rules(rules, boxes):
    """The rules that are not some box's border, nor inside one."""
    from .evidence import Rules

    if not rules or not boxes:
        return rules

    def within(box, y=None, x=None, a=0.0, b=0.0) -> bool:
        x0, y0, x1, y1 = box.bbox
        if y is not None:
            return y0 - 2.5 <= y <= y1 + 2.5 and a >= x0 - 2.5 and b <= x1 + 2.5
        return x0 - 2.5 <= x <= x1 + 2.5 and a >= y0 - 2.5 and b <= y1 + 2.5

    return Rules(
        [r for r in rules.horizontal if not any(within(bx, y=r[0], a=r[1], b=r[2]) for bx in boxes)],
        [v for v in rules.vertical if not any(within(bx, x=v[0], a=v[1], b=v[2]) for bx in boxes)],
    )


def _clip_rules(rules, bbox):
    """The rules that belong to a box's own content.

    Segments on the box's perimeter are the border itself -- container, not
    content structure -- and treating them as rules read every box as a
    one-cell lattice.
    """
    from .evidence import Rules

    x0, y0, x1, y1 = bbox
    return Rules(
        [
            r for r in rules.horizontal
            if y0 + 2.5 < r[0] < y1 - 2.5 and r[1] >= x0 - 2 and r[2] <= x1 + 2
        ],
        [
            v for v in rules.vertical
            if x0 + 2.5 < v[0] < x1 - 2.5 and v[1] >= y0 - 2 and v[2] <= y1 + 2
        ],
    )


def _picture_selected(picture, runs) -> bool:
    """Whether the selection takes in this image.

    Most of the picture must fall inside the selection's own extent, and no
    captured text may sit on it -- text over an image would arrive twice, once
    as pixels and once as characters.
    """
    x0 = min(r.x0 for r in runs) - 5
    y0 = min(r.y0 for r in runs) - 5
    x1 = max(r.x1 for r in runs) + 5
    y1 = max(r.y1 for r in runs) + 5
    px0, py0, px1, py1 = picture.bbox
    overlap = max(0.0, min(x1, px1) - max(x0, px0)) * max(
        0.0, min(y1, py1) - max(y0, py0)
    )
    area = (px1 - px0) * (py1 - py0)
    if area <= 0 or overlap < area * 0.6:
        return False
    return not any(
        px0 <= (r.x0 + r.x1) / 2 <= px1 and py0 <= (r.y0 + r.y1) / 2 <= py1
        for r in runs
    )


def _block_top(block) -> float:
    if isinstance(block, Divider):
        return block.y
    bbox = getattr(block, "bbox", None)
    if bbox and not hasattr(block, "lines"):
        return bbox[1]
    ys = [r.y0 for r in block.runs]
    return min(ys) if ys else (bbox[1] if bbox else 0.0)


def _weave_pictures(blocks: list, pictures: list) -> None:
    """Insert pictures into the block sequence at their vertical positions."""
    for picture in sorted(pictures, key=lambda p: p.bbox[1]):
        at = len(blocks)
        for i, b in enumerate(blocks):
            if _block_top(b) > picture.bbox[1]:
                at = i
                break
        blocks.insert(at, picture)


def _containers(boxes, lines) -> list:
    """The boxes that are containers on the Docs route: side by side with
    another box, or as wide as the selection. A small box beside running text
    is a column of that text there (`columns.py`) and is left to it."""
    if not boxes:
        return boxes
    left = min(l.bbox[0] for l in lines)
    right = max(l.bbox[2] for l in lines)
    span = max(right - left, 1.0)
    keep = []
    for b in boxes:
        wide = (b.bbox[2] - b.bbox[0]) >= 0.6 * span
        sibling = any(
            o is not b
            and min(o.bbox[3], b.bbox[3]) - max(o.bbox[1], b.bbox[1]) > 0
            for o in boxes
        )
        if wide or sibling:
            keep.append(b)
    return keep


def _boxed_analysis(lines, boxes, rules, marks, bands, analyser=analyse) -> Analysis:
    """Analyse a page whose content is (partly) held in drawn boxes.

    Each box's lines are a document of their own, laid out against the box's
    margins; lines in different boxes are unrelated however neatly they share
    a baseline. Boxes overlapping vertically are arranged onto one BoxGrid so
    that side-by-side boxes can sit side by side at the destination.
    """
    inside: dict[int, list] = {i: [] for i in range(len(boxes))}
    outside = []
    for line in lines:
        cx = (line.bbox[0] + line.bbox[2]) / 2
        cy = (line.bbox[1] + line.bbox[3]) / 2
        best = None
        for i, box in enumerate(boxes):
            x0, y0, x1, y1 = box.bbox
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                area = (x1 - x0) * (y1 - y0)
                if best is None or area < best[1]:
                    best = (i, area)
        if best is not None:
            inside[best[0]].append(line)
        else:
            outside.append(line)

    composite = Analysis()
    owners: dict[int, Analysis] = {}

    def absorb(sub: Analysis) -> Analysis:
        composite.warnings.extend(sub.warnings)
        for cand in sub.ambiguous:
            composite.ambiguous.append(cand)
            owners[id(cand)] = sub
        return sub

    subs = [
        (box, absorb(analyser(inside[i], _clip_rules(rules, box.bbox), marks, bands)))
        for i, box in enumerate(boxes)
    ]
    # The boxes' own borders are containers, not rules between the blocks
    # around them: read as rules, each callout's top and bottom edge arrived as
    # a section divider on either side of it, two lines where the page draws a
    # box.
    out_sub = absorb(analyser(outside, _outside_rules(rules, boxes), marks, bands))
    # A box whose whole content is one layout table -- a callout's badge beside
    # its text -- is that table with the box's border on its outer edges, not
    # a table inside a one-cell table: Docs' own form cannot be checked with a
    # table nested in a cell (its characters arrive twice), and one bordered
    # table is what a person would draw.
    framed: list[tuple[float, object]] = []
    kept_subs = []
    for box, sub in subs:
        if (
            len(sub.blocks) == 1
            and isinstance(sub.blocks[0], Table)
            and sub.blocks[0].method == "columns"
        ):
            table = sub.blocks[0]
            table.border = box.color
            # The table keeps its own extent (its columns and the wrap test
            # inside them are measured against it); the frame is drawn on it.
            framed.append((box.bbox[1], table))
        else:
            kept_subs.append((box, sub))
    subs = kept_subs

    # Boxes overlapping vertically share a band, transitively; each band
    # becomes one grid.
    groups: list[list] = []
    for item in sorted(subs, key=lambda s: s[0].bbox[1]):
        for group in groups:
            if any(
                min(item[0].bbox[3], other.bbox[3])
                - max(item[0].bbox[1], other.bbox[1])
                > 0
                for other, _ in group
            ):
                group.append(item)
                break
        else:
            groups.append([item])

    elements: list[tuple[float, object]] = []
    for group in groups:
        grid = arrange_boxes(group)
        elements.append((grid.bbox[1], grid))
    for block in out_sub.blocks:
        if isinstance(block, Divider):
            y = block.y
        else:
            y = min((r.y0 for r in block.runs), default=0.0)
        elements.append((y, block))
    elements.extend(framed)
    elements.sort(key=lambda e: e[0])
    composite.blocks = [e[1] for e in elements]
    composite.owners = owners
    return composite


@dataclass
class Result:
    rendered: Rendered
    layers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables: int = 0
    pages: list[int] = field(default_factory=list)
    inference_calls: int = 0
    elapsed: float = 0.0
    integrity_ok: bool = True
    # How much the application said was selected, folded, beside how much of it
    # came back. Reported 2026-08-07: "I tried to copy the entire document but
    # only part of it pasted", and the log said only how long the *answer* was --
    # so there was no way to tell a short report from a lost tail without a
    # human at the trackpad. These two numbers separate them in one line.
    reported: int = 0
    recovered: int = 0
    # What the paste was built from, kept so the user can rearrange it and
    # copy again (`switch/editor.py`). The blocks are the structure the
    # renderer drew; the runs are what the checks were run against; the
    # shading is the page's own backdrop. All in memory, all for this one
    # capture, none of it read by anything but the editor.
    blocks: list = field(default_factory=list)
    captured_runs: list = field(default_factory=list)
    shading: object = None
    profile: str = "document"
    # Per page, everything the analysis was given -- the lines, the drawn rules,
    # marks, bands, boxes, list depths, pictures and the page's size -- so the
    # editor can move a line and read the page again with the same rules.
    pages_analysed: list = field(default_factory=list)


ANCHOR = 60
# Share of the selection that must be found in the file before the file is
# trusted as the source of it.
MIN_LOCATED_FRACTION = 0.9
# How closely an approximately matched span must read like the selection before
# the file is believed to be its source. High enough that a page which merely
# shares an alphabet loses, low enough to survive an application dropping a few
# glyphs of a formula it could not order.
MIN_APPROXIMATE_RATIO = 0.55
# A page must hold this share of the selection's characters to be worth the cost
# of ordering it, and at most this many pages are ever ordered.
PAGE_COVERAGE_MIN = 0.15
PAGE_CANDIDATES = 6

# A run shorter than this proves nothing about what was selected -- "$", "0.00"
# and a lone digit occur all over a page -- so only runs at least this long are
# ever judged absent.
UNREPORTED_MIN = 8
# How much of a run the alignment has to vouch for before it counts as
# reported. Well under half, deliberately: the rungs this guards are the ones
# for applications that drop glyphs mid-run, and dropping a run they merely
# garbled would be worse than keeping one they never sent.
UNREPORTED_COVERAGE = 0.4
# Aligning is quadratic in the worst case. Beyond this the surplus is skipped
# rather than risk the hotkey's budget -- stated here because a cap is a silent
# answer of "nothing to remove", and this one buys back the status quo, not a
# claim about the page.
UNREPORTED_MAX_CHARS = 6000


# How much of what the application says it has must also be in the region the
# drag names. Not a matching threshold -- the drag is the authority and stays
# it -- but a guard against believing a *stale* drag: one made before the user
# selected something else with the keyboard, or in another window entirely.
DRAG_AGREEMENT = 0.5
# ...and how much of the report may lie outside the drag before the drag is
# disbelieved. Preview's own noise is a few glyphs; a stale drag misses lines.
DRAG_EXCESS = 0.15


def _words(text: str) -> Counter:
    """Words of `text`, for comparing two readings of the same region.

    Words, not characters. Two different paragraphs of the same page share
    almost all of their letters and almost none of their words, and telling
    "the drag names the wrong region" from "the application dropped some
    glyphs" is the only thing this comparison is for.
    """
    out: Counter = Counter()
    for token in text.lower().split():
        token = "".join(c for c in token if c.isalnum())
        if len(token) >= 3:
            out[token] += 1
    return out


def _drag_agrees(found: dict, index_for, reported: str) -> bool:
    """Whether the region the drag names is the selection the application sees.

    The drag is measured and the application's text is not, so this is not a
    match: it is the one thing geometry cannot tell on its own, which is whether
    the gesture it recorded is the gesture that made *this* selection. A drag
    the user made a minute ago in a different part of the document would map
    perfectly onto a region nobody asked for.

    Compared as a bag of words, so that an application reordering its report --
    which Preview does on every rotated or multi-column page -- costs nothing,
    exactly as it costs nothing in the integrity check for the same reason.
    """
    if not reported.strip():
        return True
    want = _words(reported)
    if not want:
        # A formula, a table of figures: nothing word-like to compare. The drag
        # is the better evidence in precisely those cases, so it is believed.
        return True
    # Joined on the runs, not concatenated. A PDF stores word gaps as kerning
    # offsets rather than space characters (C4), so the raw stream reads
    # "Number :423667USDInvoice" and has no words in it at all — every token
    # would miss and every drag would look stale.
    from .evidence import slice_runs

    got = _words(" ".join(
        run.text
        for n, (a, b) in sorted(found.items())
        for run in slice_runs(index_for(n).primary, a, b)
    ))
    shared = sum((want & got).values())
    if shared < DRAG_AGREEMENT * sum(want.values()):
        return False
    # The other direction. The report may hold *less* than the drag -- Preview
    # omits glyphs it cannot order, and on the remittance stub it left out the
    # column the drag rightly took -- but never much more: a report a quarter
    # larger than the region the drag names is a selection the drag did not
    # make. A click to focus the window, then select-all, then the hotkey left
    # a zero-length "drag" mid-page and 5417 of 7257 characters came back,
    # with the top of the left column gone.
    missing = sum((want - got).values())
    return missing <= DRAG_EXCESS * sum(want.values())


def _reported_only(runs: list[Run], text: str) -> list[Run]:
    """Drop runs the application's own report contains no trace of.

    The approximate and content rungs both answer with a contiguous *range* of
    the page, so whatever the page stores between the first and last selected
    character travels too. On a two-column layout that is the other column: a
    remittance stub's payee block, which the drag never touched, arrived wedged
    between the invoice date and the taxes, because the file reads that stub
    straight across both columns -- the same fact that had already cost the
    exact rungs their match. It also narrowed every column enough to wrap the
    amounts, so the boundary failure and the layout failure were one bug.

    The report is a *sequence*, so the question is asked once, of the whole
    range, as one monotonic alignment: a run genuinely selected is vouched for
    at a position consistent with its neighbours, while an intruder can only
    pick up whatever characters the alignment did not need elsewhere. Asking it
    per run instead lets an intruder match a phrase used further along -- "and
    PO Number: 26-00025" scored on the "Number: 2" of the invoice number and
    survived.

    Only what is provably absent is removed. A run survives unless it is long
    enough to be evidence in its own right and the alignment vouches for almost
    none of it -- an application that drops glyphs still leaves most of a long
    run in place, which is the whole reason these rungs exist. Nothing here runs
    on an exact match, where the range *is* the selection.
    """
    folded = fold(text)
    pieces = [fold(run.text) for run in runs]
    whole = "".join(pieces)
    # No surplus, nothing to remove -- and the alignment is not worth its cost.
    if not folded or len(whole) <= len(folded):
        return runs
    if len(whole) > UNREPORTED_MAX_CHARS or len(folded) > UNREPORTED_MAX_CHARS:
        return runs

    covered = bytearray(len(whole))
    for start, _, size in difflib.SequenceMatcher(
        None, whole, folded, autojunk=False
    ).get_matching_blocks():
        for i in range(start, start + size):
            covered[i] = 1

    keep = []
    offset = 0
    for run, piece in zip(runs, pieces):
        length = len(piece)
        vouched = sum(covered[offset : offset + length])
        offset += length
        if length < UNREPORTED_MIN or vouched >= length * UNREPORTED_COVERAGE:
            keep.append(run)
    return keep or runs


def _attribution_is_sound(cap: Capture) -> bool:
    """Whether the application's per-page split of the selection can be believed.

    Preview offers page elements that each claim a share of the selection, but
    what they return is inconsistent: some report the entire selection rather
    than their own part, and others report nothing at all. Accepting that at face
    value sends the wrong text to every page. It is only used when the pages
    actually partition the selection, which is cheap to check and always true
    when the attribution is real.
    """
    texts = {k: v for k, v in cap.page_texts.items() if v.strip()}
    if not texts:
        return False
    joined = fold("".join(texts[k] for k in sorted(texts)))
    if joined != fold(cap.text):
        return False
    return len(set(texts.values())) == len(texts)


def candidate_pages(doc, text: str) -> list[int]:
    """The pages that could hold this selection, cheapest test first.

    Locating a selection means building three orderings of a page and folding
    each, which costs ~100ms a page -- 1.5s across a fourteen-page document, and
    the whole of it was paid whenever the first, exact attempt failed. Reading a
    page's raw text costs about a millisecond, and a page that does not hold the
    selection's characters cannot hold the selection.

    Deliberately loose. A selection spanning a page break leaves each side with
    only its own half, so the bar is set where a page contributing a *fragment*
    still qualifies, and the ranking rather than the threshold is what keeps the
    scan short (NFR-2).
    """
    want = Counter(fold(text))
    if not want:
        return list(range(doc.page_count))
    total = sum(want.values())
    scored = []
    for pageno in range(doc.page_count):
        try:
            have = Counter(fold(doc[pageno].get_text()))
        except Exception:
            scored.append((1.0, pageno))  # unreadable: do not rule it out
            continue
        shared = sum(min(n, have[c]) for c, n in want.items())
        if shared >= total * PAGE_COVERAGE_MIN:
            scored.append((shared / total, pageno))
    scored.sort(key=lambda s: -s[0])
    return sorted(pageno for _, pageno in scored[:PAGE_CANDIDATES])


def _page_needles(cap: Capture, pages: list[int], indexes) -> dict[int, str]:
    """Decide which text to look for on which page.

    Falls back to searching the file: find the page where the selection starts,
    then let each page consume as much of the remainder as it can account for.
    Containment is tested on folded text, which is monotone in the prefix length,
    so the longest prefix a page holds can be found by bisection.
    """
    if _attribution_is_sound(cap):
        return {
            k: v for k, v in cap.page_texts.items() if v.strip() and k in set(pages)
        }

    remaining = cap.text
    head = fold(remaining)[:ANCHOR]
    start = 0
    for position, pageno in enumerate(pages):
        if head and indexes(pageno).contains(head):
            start = position
            break

    out: dict[int, str] = {}
    for pageno in pages[start:]:
        if not fold(remaining):
            break
        matcher = indexes(pageno)
        lo, hi, best = 1, len(remaining), 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if matcher.contains(remaining[:mid]):
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if best and fold(remaining[:best]):
            out[pageno] = remaining[:best]
            remaining = remaining[best:]
        elif out:
            break  # the selection has been fully accounted for

    # Any single character can be found on almost any page, so a selection that
    # is not in this document at all still matches, one letter at a time, into
    # nonsense. Requiring the pieces to account for nearly all of the selection
    # is what separates a real location from that noise.
    located = sum(len(fold(v)) for v in out.values())
    if located < len(fold(cap.text)) * MIN_LOCATED_FRACTION:
        return {}
    return out


# Above this share of a selection's extent, pictures matter more than the
# layout Docs' own form buys, and that form is not offered (see there).
PICTURE_SHARE_FOR_HTML = 0.25


def process(
    cap: Capture, allow_inference: bool = False, profile: str = "document"
) -> Result:
    """Turn a capture into clipboard-ready representations.

    `profile` selects what the output is optimised for. "document" is the rich
    form every destination has always received. "spreadsheet" lays the same
    blocks out as rows of cells instead -- same characters, different shape.
    "docs" is the document form plus Google Docs' own clipboard form beside it.
    """
    started = time.monotonic()
    warnings = list(cap.warnings)
    layers = list(cap.layers)

    if not cap.text.strip():
        return Result(
            rendered=Rendered(html="", text="", warnings=warnings),
            layers=layers,
            warnings=warnings,
            elapsed=time.monotonic() - started,
        )

    # Without the source file only the application's own text is available. That
    # still produces a correct plain result, with the loss stated (A8, FR-9).
    if cap.document is None or cap.document.suffix.lower() != ".pdf":
        warnings.append(
            "no PDF source available: emitting plain text only, "
            "without typography or structure"
        )
        return Result(
            rendered=Rendered(html="", text=cap.text, warnings=warnings),
            layers=layers,
            warnings=warnings,
            elapsed=time.monotonic() - started,
        )

    import fitz

    from .evidence import (
        Backdrop,
        PageMatcher,
        Pixels,
        extract_fills,
        extract_marks,
        extract_rules,
        find_bands,
        group_lines,
        mark_underlines,
        order_variants,
        slice_runs,
        split_at_dividers,
        split_at_links,
        unreported_markers,
    )

    try:
        doc = fitz.open(str(cap.document))
    except Exception as exc:
        warnings.append(f"cannot read {cap.document.name}: {exc}; plain text only")
        return Result(
            rendered=Rendered(html="", text=cap.text, warnings=warnings),
            layers=layers,
            warnings=warnings,
            elapsed=time.monotonic() - started,
        )

    cache: dict[int, PageMatcher] = {}

    def index_for(pageno: int) -> PageMatcher:
        if pageno not in cache:
            cache[pageno] = PageMatcher(order_variants(doc, pageno))
        return cache[pageno]

    located: dict[int, tuple] = {}

    # Rung 0. The drag itself, mapped through the pages' own rectangles on
    # screen. Nothing is searched for and nothing is compared: the endpoints are
    # measured, and what lies between them comes from the file. Every rung below
    # this one exists to guess at the answer this one knows, so it is tried
    # first and, when it holds, the rest are never reached.
    if cap.drag is not None and cap.drag.usable():
        found = _geometry.spans(cap.drag, doc, lambda n: index_for(n).primary)
        if found and _drag_agrees(found, index_for, cap.text):
            located = {n: (index_for(n).primary, s) for n, s in found.items()}
            if "drag-geometry" not in layers:  # `capture` already noted it
                layers.append("drag-geometry")

    # Positional matching first: it is exact, and it is what nearly every
    # document allows. Only when no ordering reproduces the application's own
    # does matching fall back to content.
    # Which pages are even worth ordering, decided on the raw text alone.
    pages = [] if located else candidate_pages(doc, cap.text)

    for pageno, needle in _page_needles(cap, pages, index_for).items():
        index, span = index_for(pageno).find(needle)
        if span is not None:
            located[pageno] = (index, span)

    # `_page_needles` splits the selection across pages by *exact* containment,
    # which is all-or-nothing: when no page holds the selection exactly it hands
    # back nothing at all, and the approximate matcher inside `find` -- which
    # handles precisely this case -- was never reached. A page of formulae is
    # where that bites. Every glyph is its own run, so the application reports
    # them in an order the file does not use and drops some entirely; a fraction
    # arrived as "b d f = K" with its own numerator missing. Nothing about that
    # selection is exact, and the whole thing then fell back to plain text.
    #
    # So ask each page to locate the selection whole, and keep the best answer
    # rather than the first: an approximate match will succeed on more than one
    # page, and the strongest is the one that means anything.
    if not located:
        best = None
        for pageno in pages:
            index, span = index_for(pageno).find(cap.text)
            if span is None:
                continue
            score = difflib.SequenceMatcher(
                None, fold(index.raw[span[0] : span[1]]), fold(cap.text),
                autojunk=False,
            ).ratio()
            if best is None or score > best[0]:
                best = (score, pageno, index, span)
        if best and best[0] >= MIN_APPROXIMATE_RATIO:
            located[best[1]] = (best[2], best[3])
            layers.append("approximate-span")
            warnings.append(
                "this application does not report this selection the way the "
                "file stores it, so it was matched approximately; its "
                "boundaries may be off by a character or two"
            )

    if not located:
        for pageno in pages:
            index, span = index_for(pageno).find_by_content(cap.text)
            if span is not None:
                located[pageno] = (index, span)
        if located:
            layers.append("content-recovery")
            warnings.append(
                "this application reports its selection in a different order "
                "than the file stores it, so the selection was recovered by "
                "content; its boundaries may be approximate"
            )

    if not located:
        warnings.append(
            "the selection could not be located in the source file; "
            "emitting plain text only"
        )
        return Result(
            rendered=Rendered(html="", text=cap.text, warnings=warnings),
            layers=layers,
            warnings=warnings,
            elapsed=time.monotonic() - started,
        )
    layers.append("pdf-typography")

    blocks = []
    captured_runs: list[Run] = []
    pages_analysed: list = []
    raw_captured_parts: list[str] = []
    calls = 0
    tables = 0
    shading = Shading()
    analysed: list[tuple] = []
    glyphs_recovered = 0
    glyphs_inferred = 0
    glyphs_unresolved = 0
    glyphs_model_wanted = False
    pictures_carried = 0
    picture_share = 0.0

    for pageno in sorted(located):
        index, span = located[pageno]
        runs = slice_runs(index, *span)
        # Both inexact rungs answer with a contiguous range, so the range can
        # hold content the application never reported. Only there: on an exact
        # match the range *is* the selection, and filtering it would be a way to
        # lose characters the file and the application agree on.
        if "approximate-span" in layers or "content-recovery" in layers:
            runs = _reported_only(runs, cap.text)
        # The drag route has better evidence than any of that: it knows where
        # the pointer went, so it can tell a column the user never entered from
        # one they did.
        elif "drag-geometry" in layers and cap.drag is not None:
            rect = doc[pageno].rect
            extent = _geometry.x_range(cap.drag, pageno, rect.width, rect.height)
            if extent:
                runs = _geometry.confine_to_column(runs, *extent)
        if not runs:
            continue
        # What the file's text map actually said, before any recovery -- the
        # form the application's own report is compared against below.
        raw_captured_parts.append("".join(r.text for r in runs))

        # Characters the file's ToUnicode map lost (U+FFFD) are recovered from
        # the embedded font's own tables, or -- allowed and verified -- a model.
        # After location, deliberately: the application reports them unknown
        # too, and locating depends on both sides folding alike.
        recovery = _glyphs.recover(doc, pageno, runs, allow_inference)
        runs = recovery.runs
        glyphs_recovered += recovery.from_tables
        glyphs_inferred += recovery.from_model
        glyphs_unresolved += recovery.unresolved
        glyphs_model_wanted = glyphs_model_wanted or recovery.model_wanted
        calls += recovery.model_calls
        warnings.extend(recovery.notes)

        rules = extract_rules(doc, pageno)
        # A span MuPDF merged across a drawn cell edge is two cells, and the
        # document says where the edge is. Before lines are grouped, so a piece
        # is never assigned to a column its neighbour drew a line against.
        runs = split_at_dividers(doc, pageno, runs, rules)
        # A link over part of a run: the annotation says where it starts and
        # stops, so the run is cut there and the piece under it linked.
        runs = split_at_links(doc, pageno, runs)

        captured_runs.extend(runs)

        # An underline is a rule drawn under a word, not an attribute the file
        # carries (C4), so it has to be read back off the geometry (FR-4).
        mark_underlines(runs, rules)

        # Rasterising costs nothing on the overwhelming majority of pages, which
        # paint nothing at all; it is only reached where there is a fill whose
        # true colour is in question.
        fills = extract_fills(doc, pageno)
        pixels = Pixels.of(doc[pageno]) if fills else None
        if fills and pixels is None:
            warnings.append(
                f"page {pageno + 1} could not be rendered, so any fill the page "
                "composites is reproduced as the colour it declares"
            )
        backdrop = Backdrop(fills, pixels)
        if shading.backdrop is None:
            shading = Shading(
                backdrop,
                backdrop.page(
                    (
                        min(r.x0 for r in runs),
                        min(r.y0 for r in runs),
                        max(r.x1 for r in runs),
                        max(r.y1 for r in runs),
                    )
                ),
            )

        lines = group_lines(runs)
        # Bullets drawn as art, plus bullets that are real characters the
        # application did not report because the file stores them after the
        # text they introduce. Both are markers the list markup has to supply.
        marks = extract_marks(doc, pageno, rules) + unreported_markers(
            doc, pageno, runs
        )
        bands = find_bands(backdrop, body_size(lines))
        # A drawn enclosure is a container: its content is a document of its
        # own, and lines in two boxes are unrelated however neatly they share
        # a baseline. Only boxes the selection actually fills count.
        from .evidence import extract_boxes

        boxes = [
            b for b in extract_boxes(doc, pageno)
            if _box_covered(b, lines) and not _page_frame(b, lines)
        ]
        # Docs' own form can carry a layout table, so on that profile
        # side-by-side stacks are laid out by their measured columns first
        # (`columns.py`); every other profile keeps the analysis it always had.
        analyser = analyse
        if profile == "docs":
            from .columns import analyse_columns

            analyser = analyse_columns
            # A drawn box beside text is a column of the same region on this
            # route -- the I-20's Class of Admission box beside three rows of
            # names -- so a lone box beside text is not taken apart first.
            # A box with a sibling beside it (a strip of KPI cards) or one
            # spanning the selection (a callout) is a container all the same,
            # and its border is what the reader sees.
            boxes = _containers(boxes, lines)
        if boxes:
            analysis = _boxed_analysis(lines, boxes, rules, marks, bands, analyser)
        else:
            analysis = analyser(
                lines, rules, marks, bands,
                page_depths=_page_list_depths(doc, pageno, lines, marks),
            )
        # Images the selection takes in travel with it. They carry no
        # characters, so like dividers this is fidelity the integrity check
        # never has to pay for.
        from .evidence import extract_pictures

        pictures = [
            p for p in extract_pictures(doc, pageno)
            if _picture_selected(p, runs)
        ]
        if pictures:
            _weave_pictures(analysis.blocks, pictures)
            pictures_carried += len(pictures)
            # How much of the selection is picture, for the docs profile's
            # choice below: text extent against picture extent, on this page.
            text_area = sum(
                (r.x1 - r.x0) * (r.y1 - r.y0) for r in runs
            )
            picture_area = sum(
                (p.bbox[2] - p.bbox[0]) * (p.bbox[3] - p.bbox[1]) for p in pictures
            )
            picture_share = max(
                picture_share, picture_area / max(text_area + picture_area, 1.0)
            )
        warnings.extend(analysis.warnings)
        analysed.append((pageno, analysis, rules, marks))
        page_rect = doc[pageno].rect
        pages_analysed.append(
            {
                "pageno": pageno,
                "lines": lines,
                "rules": rules,
                "marks": marks,
                "bands": bands,
                "boxes": boxes,
                "page_depths": _page_list_depths(doc, pageno, lines, marks),
                "pictures": pictures,
                "size": (float(page_rect.width), float(page_rect.height)),
            }
        )

    # Ambiguous regions are adjudicated together rather than one page at a time.
    # The questions are independent, so asking them in sequence would make the
    # user wait for the sum of them; asked at once, the wait is the slowest one.
    pending = [
        (pageno, analysis, candidate, rules, marks)
        for pageno, analysis, rules, marks in analysed
        for candidate in analysis.ambiguous
    ]
    if pending and not allow_inference:
        warnings.append(
            f"{len(pending)} aligned region(s) left flat because structural "
            "inference is off (pass --allow-inference)"
        )
    elif pending:
        if len(pending) > SETTINGS.max_calls:
            warnings.append(
                f"inference budget reached; {len(pending) - SETTINGS.max_calls} "
                "region(s) left flat"
            )
            pending = pending[: SETTINGS.max_calls]

        from concurrent.futures import ThreadPoolExecutor

        from .infer import adjudicate

        calls += len(pending)
        with ThreadPoolExecutor(max_workers=min(4, len(pending))) as pool:
            verdicts = list(
                pool.map(lambda job: adjudicate(job[2], job[3]), pending)
            )

        for (pageno, analysis, candidate, _, marks), verdict in zip(pending, verdicts):
            if verdict is None:
                warnings.append(f"page {pageno + 1}: adjudication unavailable")
            elif verdict.kind == "table" and verdict.confidence >= ACCEPT_CONFIDENCE:
                # A candidate found inside a drawn box belongs to that box's
                # own analysis; promoting it there is what makes the table
                # appear inside the box's cell.
                promote(
                    getattr(analysis, "owners", {}).get(id(candidate), analysis),
                    candidate,
                    verdict.header_rows,
                    verdict.confidence,
                    marks,
                )
            else:
                warnings.append(
                    f"page {pageno + 1}: region left flat "
                    f"({verdict.kind}, {verdict.confidence:.0%}) -- {verdict.reason}"
                )

    # What was recovered, and what was not, stated plainly (SR-2). The AI rung
    # is disclosed by name whenever it decided a character.
    if glyphs_recovered:
        layers.append("glyph-recovery")
        warnings.append(
            f"{glyphs_recovered} character(s) had no identity in the file's "
            "text map; recovered from the embedded font's own tables"
        )
    if glyphs_inferred:
        layers.append("glyph-inference")
        warnings.append(
            f"{glyphs_inferred} character(s) had no identity anywhere in the "
            f"file; identified by AI ({SETTINGS.model}), accepted only after "
            "the answer matched the glyph's own shape"
        )
    if pictures_carried:
        layers.append("pictures")
        warnings.append(
            f"{pictures_carried} image(s) reproduced from the page"
        )
    if glyphs_unresolved:
        message = (
            f"{glyphs_unresolved} character(s) have no recoverable identity "
            "and will paste as �"
        )
        if glyphs_model_wanted:
            message += " (run with --allow-inference to let AI attempt them)"
        warnings.append(message)

    for _, analysis, _, _ in analysed:
        blocks.extend(analysis.blocks)

    if not blocks:
        warnings.append("nothing could be reconstructed; emitting plain text only")
        return Result(
            rendered=Rendered(html="", text=cap.text, warnings=warnings),
            layers=layers,
            warnings=warnings,
            elapsed=time.monotonic() - started,
        )

    from .structure import Table

    tables = sum(1 for b in blocks if isinstance(b, Table))

    captured_text = "".join(r.text for r in captured_runs)
    # The application cannot report a character the file's own map lost, so the
    # boundary comparison is made against the pre-recovery text; comparing the
    # recovered form would warn about every character recovery repaired.
    raw_captured = "".join(raw_captured_parts)
    # Not on the drag route. There the file *is* the answer, and the
    # application's own reading is only ever a sanity check on which region was
    # pointed at, so a difference between the two is the mechanism working
    # rather than something to report on every capture.
    if "drag-geometry" not in layers and fold(raw_captured) != fold(cap.text):
        # The file and the application disagree about the selection's extent.
        # Reported rather than hidden (SR-2); the file's text is still used,
        # since it is the higher-fidelity layer.
        warnings.append(
            "selection boundaries differ slightly between the application and "
            f"the file ({len(fold(cap.text))} vs {len(fold(raw_captured))} chars)"
        )

    if profile == "spreadsheet":
        rendered = render_grid(blocks, warnings)
    elif profile == "message":
        rendered = render_message(blocks, warnings)
    else:
        rendered = render(blocks, warnings, shading)
    # A form with no rich representation has nothing for the first check to
    # read; the plain check below is the whole of SR-1 there, which is why the
    # message form enumerates every character it adds.
    ok, message = verify(rendered, captured_text) if rendered.html else (True, "")
    if ok:
        ok, message = verify_text(rendered, captured_text)
    if ok:
        ok, message = verify_runs(blocks, captured_runs)
    if not ok:
        # The reconstruction cannot be trusted, so it is not offered at all.
        warnings.append(f"integrity check failed ({message}); falling back to plain text")
        rendered = Rendered(html="", text=cap.text, warnings=warnings)

    if profile == "docs" and rendered.html and picture_share >= PICTURE_SHARE_FOR_HTML:
        # Docs' own form cannot carry an image by any means a clipboard has
        # (data URI, placeholder plus PNG, public URL: all refused -- it takes
        # only ids of images it hosts). Where the pictures are a large part of
        # the selection -- a diagram, an image page -- losing them costs more
        # than the layout gains, so Docs is left the HTML, which carries them.
        warnings.append(
            f"Docs form not offered: pictures are {picture_share:.0%} of this "
            "selection and Docs' own form cannot carry images; Docs will read the "
            "HTML, which has them"
        )
    elif profile == "docs" and rendered.html:
        # Built from the HTML the check above has just passed, and checked
        # again against it (`docs_payload`). A failure here costs the payload,
        # never the capture: the HTML beside it is exactly the ⌥⇧C copy.
        try:
            from .gdocs import docs_payload

            rendered.docs, reason, pictures = docs_payload(rendered.html)
        except Exception as exc:  # pragma: no cover - a format we misjudged
            rendered.docs, reason, pictures = None, repr(exc), 0
        if rendered.docs is None:
            warnings.append(f"Docs form not offered: {reason}; Docs will read the HTML")
        elif pictures:
            warnings.append(
                f"{pictures} picture(s) are not in the Docs form: Docs only draws "
                "images it hosts. The HTML beside it still carries them."
            )

    symbols = _emit.unrenderable(rendered.text)
    if symbols:
        warnings.append(
            f"{symbols} character(s) come from a symbol font and have no "
            "meaning outside it; they are carried unchanged and will paste as "
            "empty boxes"
        )

    # What the application said was selected, against what came back. On the
    # drag rung the file is the answer and the report is only a staleness test,
    # so a difference there means nothing; on every other rung the report *is*
    # the request, and coming back with much less of it than was asked for is
    # the "only part of it pasted" symptom, which until now was silent.
    reported = len(fold(cap.text))
    recovered = len(fold(rendered.text))
    if (
        "drag-geometry" not in layers
        and reported
        and recovered < reported * MIN_LOCATED_FRACTION
    ):
        warnings.append(
            f"the application reported {reported} characters as selected and "
            f"only {recovered} were found in the file; the rest of the "
            "selection is missing from this copy"
        )

    rendered.warnings = warnings
    rendered.integrity_ok = ok
    return Result(
        rendered=rendered,
        layers=layers,
        warnings=warnings,
        tables=tables,
        pages=sorted(located),
        inference_calls=calls,
        elapsed=time.monotonic() - started,
        integrity_ok=ok,
        reported=reported,
        recovered=recovered,
        blocks=blocks,
        captured_runs=captured_runs,
        shading=shading,
        profile=profile,
        pages_analysed=pages_analysed,
    )
