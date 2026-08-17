"""Rendering recovered structure into clipboard representations.

One copy carries several representations and the destination picks the richest
one it understands (C3). Google Docs reaches for HTML, Word for RTF, a chat
client for plain text; offering all three simultaneously is what makes a single
paste behave correctly everywhere (FR-18, FR-19).

Formatting is written as explicit inline style rather than semantic markup. A
`<h1>` would let the destination substitute its own idea of a heading; an
explicit point size and family reproduces what the user actually selected.
"""

from __future__ import annotations

import html as html_mod
import re
import statistics
from dataclasses import dataclass, field

from .config import SETTINGS
from .model import Line, Run, fold, strip_foundry
from .structure import (
    Block,
    BoxGrid,
    Divider,
    Paragraph,
    Picture,
    Table,
    line_separator,
    marker_kind,
    marker_length,
    marker_value,
    set_apart,
)


@dataclass
class Rendered:
    html: str
    text: str
    # Same content, sizes pre-compensated for AppKit's HTML-to-RTF importer.
    rtf_html: str = ""
    rtf: bytes | None = None
    # List markers removed because the list markup draws its own. Tracked so the
    # content check can account for them instead of tolerating a discrepancy.
    dropped_markers: str = ""
    # Markers the plain form writes out, because plain text has no list markup to
    # draw them. Enumerated for the same reason, from the other direction.
    added_markers: str = ""
    warnings: list[str] = field(default_factory=list)
    integrity_ok: bool = True
    # Google Docs' own clipboard form (`gdocs.py`), only on the `docs` profile.
    # One more representation beside HTML, RTF and plain (C3); Docs takes it
    # in preference to the HTML, every other destination never sees it.
    docs: bytes | None = None


# ---------------------------------------------------------------------------
# Inline style
# ---------------------------------------------------------------------------

# Producers frequently set the descriptor's serif bit wrongly -- Lato, a
# sans face, is commonly flagged serif -- and the flag is the only signal MuPDF
# has. Where the family is recognisable by name, the name wins, because the
# fallback decides what the reader sees when the embedded font is unavailable.
_KNOWN_SANS = re.compile(
    r"^(lato|helvetica|arial|roboto|opensans|montserrat|calibri|verdana|tahoma|"
    r"nimbussan|nimbussanl|texgyreheros|liberationsans|freesans|dejavusans|"
    r"futura|gill|franklin|avenir|inter|poppins|nunito|raleway|ubuntu|lucida|"
    r"dejavusans|liberationsans|sourcesans|notosans|segoe|leaguegothic|oswald|"
    r"museo|proximanova|circular|graphik|gotham|myriad|frutiger|univers)",
    re.I,
)

_FALLBACK = {
    "mono": "'SF Mono', Menlo, monospace",
    "serif": "'Times New Roman', Times, serif",
    "sans": "'Helvetica Neue', Helvetica, Arial, sans-serif",
}


def _generic(run: Run) -> str:
    if run.mono:
        return "mono"
    if _KNOWN_SANS.match(run.family or ""):
        return "sans"
    return "serif" if run.serif else "sans"


def _family_css(run: Run) -> str:
    """A CSS family list: the document's own face, then a sane fallback."""
    fallback = _FALLBACK[_generic(run)]
    name = re.split(r"[-,]", run.font)[0] if run.font else ""
    # Stripped repeatedly, or "TimesNewRomanPSMT" keeps a "PS" that
    # "TimesNewRomanPS-BoldMT" loses, and one typeface reaches the destination
    # under two different family names.
    name = strip_foundry(name).strip()
    if not name:
        return fallback
    return f"'{name}', {fallback}"


def _run_style(run: Run, scale: float = 1.0) -> dict[str, str]:
    # Weight and slant are stated outright rather than left unsaid. A pasted
    # fragment inherits whatever the insertion point happens to be carrying, so
    # saying nothing about weight means text the document sets in roman arrives
    # bold whenever the cursor sat in a bold run.
    #
    # Black is a colour like any other and has to be said outright too. It was
    # emitted only when non-zero, so the commonest case in every document --
    # black body text -- said nothing at all about colour and arrived in
    # whatever colour the cursor was carrying. Same failure as the weight one
    # above, one property along.
    return {
        "font-family": _family_css(run),
        "font-size": f"{run.size * scale:.1f}pt",
        "font-weight": "bold" if run.bold else "normal",
        "font-style": "italic" if run.italic else "normal",
        "color": f"#{run.color or 0:06x}",
    }


def _style_attr(style: dict[str, str]) -> str:
    if not style:
        return ""
    body = ";".join(f"{k}:{v}" for k, v in style.items())
    return f' style="{html_mod.escape(body, quote=True)}"'


def _dominant(runs: list[Run], scale: float = 1.0) -> dict[str, str]:
    """The style shared by most characters, hoisted onto the container."""
    tally: dict[tuple, int] = {}
    for r in runs:
        if r.text.strip():
            key = tuple(sorted(_run_style(r, scale).items()))
            tally[key] = tally.get(key, 0) + len(r.text)
    if not tally:
        return {}
    return dict(max(tally.items(), key=lambda kv: kv[1])[0])


def _inline(
    runs_and_text: list[tuple[Run | None, str]],
    base_style: dict,
    scale: float = 1.0,
) -> str:
    """Render (run, text) pairs, emitting markup only where style departs."""
    out: list[str] = []
    for run, text in runs_and_text:
        if not text:
            continue
        esc = html_mod.escape(text)
        if run is None:
            # A tab stop only survives where whitespace is not collapsed.
            if "\t" in text:
                out.append(f'<span style="white-space:pre">{esc}</span>')
            else:
                out.append(esc)
            continue
        delta = {k: v for k, v in _run_style(run, scale).items() if base_style.get(k) != v}
        if run.superscript:
            delta["vertical-align"] = "super"
        elif run.subscript:
            delta["vertical-align"] = "sub"
        piece = esc
        if run.italic:
            piece = f"<i>{piece}</i>"
        if run.bold:
            piece = f"<b>{piece}</b>"
        if run.underline:
            piece = f"<u>{piece}</u>"
        if delta:
            piece = f"<span{_style_attr(delta)}>{piece}</span>"
        # Outside the span, so the colour and weight the document states for the
        # link text survive: a destination styles its own links and would
        # otherwise repaint them. Carries no characters, so like a divider this
        # is fidelity the integrity check never has to pay for.
        if run.link:
            piece = f'<a href="{html_mod.escape(run.link, quote=True)}">{piece}</a>'
        out.append(piece)
    return "".join(out)


def _line_pairs(lines: list[Line]) -> list[tuple[Run | None, str]]:
    """Flatten lines to (run, text) pairs, restoring inter-line gaps.

    Uses the same separator rule as `join_lines`, so the rendered output and the
    plain text always agree about what sits between two lines.
    """
    pairs: list[tuple[Run | None, str]] = []
    for position, line in enumerate(lines):
        if position:
            separator = line_separator(lines[position - 1], line)
            if separator:
                pairs.append((None, separator))
        for run in line.runs:
            pairs.append((run, run.text))
    return pairs


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


class Shading:
    """What colour to state behind a given region.

    A document that paints anything usually paints more than one thing: a page
    tint, a dark header band, alternating row fills. Answering with one colour
    for the whole selection is not merely incomplete -- it paints a header row's
    near-white type onto the body's pale fill, where it cannot be read at all.
    So the question is asked per region, of the layer that knows (`Backdrop`).
    """

    def __init__(self, backdrop=None, page: int | None = None):
        self.backdrop = backdrop
        self.page = page

    def behind(self, bbox) -> int | None:
        from .evidence import near_white

        color = self.backdrop.behind(bbox) if self.backdrop is not None else None
        if color is None:
            color = self.page
        if color is None:
            return None
        # A near-white fill is worth stating only where the surrounding page is
        # not white: an off-white row band on a yellow page is a visible band,
        # whereas the same fill on a white page is what the destination already
        # draws.
        if self.page is None and near_white(color):
            return None
        return color


def _box(lines: list[Line], fallback=None):
    boxes = [l.bbox for l in lines]
    if not boxes:
        return fallback
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _shade(inner: str, background: int | None) -> str:
    """Wrap content so its backdrop travels with it.

    Applied to the text itself rather than only to a container: a destination
    that discards block-level styling still honours an inline background, which
    is what keeps pale type legible once it leaves its dark page.
    """
    if background is None or not inner:
        return inner
    return f'<span style="background-color:#{background:06x}">{inner}</span>'


def _alignment(p: Paragraph, left_origin: float, right_edge: float) -> str:
    """Whether the document set this paragraph away from its left margin.

    A centred line reproduced as a left indent is not merely approximate: the
    indent is measured against the column the document was set in, and the
    destination lays out a different one. It lands off centre, and -- worse --
    the indent is subtracted from the width the destination has left, so a line
    that fitted on one line in the source wraps onto two.

    The test is therefore symmetry, not position. A line inset equally from both
    margins is centred whatever the two columns measure. An indent from the left
    has to be there first, or a full-width line -- inset zero on both sides, and
    so trivially symmetric -- would qualify.
    """
    if right_edge <= left_origin:
        return ""
    size = max((r.size for r in p.runs if r.text.strip()), default=10.0)
    tol = max(2.0, 0.35 * size)
    insets = [
        (l.bbox[0] - left_origin, right_edge - l.bbox[2]) for l in p.lines if l.runs
    ]
    if not insets:
        return ""
    # Every line, not just the first: a centred paragraph centres all of them,
    # and a wrapped left-aligned paragraph has one short last line that would
    # otherwise be enough to carry the whole block.
    if all(left > tol and abs(left - right) <= tol for left, right in insets):
        return "center"
    # Right alignment is accepted only for a lone line. A multi-line block
    # indented from the left and reaching the right margin is an indented
    # paragraph, which is much the commoner thing, and reading it as
    # right-aligned would move every line in it.
    if len(insets) == 1 and insets[0][0] > tol and insets[0][1] <= tol:
        return "right"
    return ""


def _stray_ordinal(blocks: list, index: int, in_cell: bool) -> bool:
    """A lone item enumerated as the middle of a sequence that is not there.

    "B. M. (HL)" is a subject's name in a timetable cell, and by its text alone
    it cannot be told from item B of a list. Emitted as one, the "B." leaves the
    text -- the list draws its own marker -- and the destination applies its own
    list indent, so two rows of the Grade 12 timetable arrived shifted right of
    every other row while their names read "M. (HL)" and "M. (SL)".

    An enumeration *counts*. That is the whole of the test, and it is what
    separates the two cases that look identical one item at a time:

      an exam paper's "(c)"  -- (a), (b) and (d) are on the page too, separated
                                by the ruled answer lines between them, so the
                                items are not adjacent and never were. A real
                                list, and it stays one.
      a timetable's "B."     -- the only other alpha item on the page is the
                                "B." of the row beneath. Two items, one ordinal,
                                nothing counting.
      an application's "Q."  -- four items, every one of them Q.

    So what is looked for is not absence of evidence but evidence against: the
    *same* ordinal used more than once, and no other value of its kind anywhere.
    A list never numbers two items alike, so a repeat is positive proof that
    these are not items at all.

    Where that evidence has to come from depends on how complete the view is,
    and the two are not the same:

      inside a table cell -- a cell arrives whole. A drag cannot take half of
        one, so an item with no sibling *here* has none, and a lone "B." is
        enough on its own. This is the timetable, whose two "B." rows sit in
        different cells and so never meet.
      at page level -- a page can be the middle of a list. A homework sheet
        holding only "2." is question 2 of a list that opened on the page
        before, and demoting it because nothing else is visible costs six
        corpus pages their numbering to buy nothing. So here it takes the
        positive proof: the *same* ordinal used twice.

    Opening the sequence needs no evidence at all: "1." or "a." is believed on
    its own, and a bullet enumerates nothing so is always believed.

    Costs nothing at the boundary: the marker is only ever removed when a list
    is actually emitted, so what a demoted item loses is the list markup, not a
    character.
    """
    b = blocks[index]
    marker = getattr(b, "marker", "")
    if not marker or marker_kind(marker) == "bullet":
        return False
    value = marker_value(marker)
    if value == 1:
        return False
    kind = marker_kind(marker)
    repeated = False
    for other in blocks:
        if other is b or getattr(other, "kind", "") != "listitem":
            continue
        theirs = getattr(other, "marker", "")
        if not theirs or marker_kind(theirs) != kind:
            continue
        if marker_value(theirs) != value:
            return False  # something of this kind counts: a real enumeration
        repeated = True
    return repeated or in_cell


def _centred_lines(lines: list[Line]) -> bool:
    """Whether a group of lines share a centre but not a left edge.

    `_alignment` reads symmetry against the margins, which is the right measure
    wherever the margins are known. Inside a table cell they are not: the cell
    is as wide as the destination decides to make it, so the caller passes no
    right edge and alignment was simply never recovered there.

    It does not have to be. Lines set centred share a midpoint *by
    construction*, whatever the cell measures around them, and lines set flush
    left share a left edge instead. The Grade 12 timetable's durations sit at
    253.2, 253.2 and 253.2 while starting at 227.1, 236.9 and 243.3.

    Reproduced as three separate left indents -- which is what a cell got --
    the widest was 23pt inside a column Google Docs gives 37pt, leaving 14pt
    for "1 hr". So the indent was not merely putting the text in the wrong
    place: it was what made the text wrap.

    Both tests are needed. Lines of similar length set flush left also share a
    centre; what separates them is that they share their left edge too.

    Asked of the whole cell, not of one paragraph. The three durations above are
    three paragraphs of one line each -- the document ends every one of them --
    so nothing inside a single paragraph could ever see that they line up.
    """
    lines = [l for l in lines if l.runs and l.text.strip()]
    if len(lines) < 2:
        return False
    return _shares_centre(lines)


def _shares_centre(lines: list[Line]) -> bool:
    """The measurement itself, over whatever set of lines it is handed."""
    size = max(
        (r.size for l in lines for r in l.runs if r.text.strip()), default=10.0
    )
    tol = max(2.0, 0.35 * size)
    centres = [(l.bbox[0] + l.bbox[2]) / 2.0 for l in lines]
    if max(centres) - min(centres) > tol:
        return False
    lefts = [l.bbox[0] for l in lines]
    return max(lefts) - min(lefts) > tol


# A destination's own default is around this, so stating anything near it says
# nothing; a document that sets its text more openly than this meant to.
LEADING_DEFAULT = 1.35
LEADING_MAX = 3.0


def _leading(p: Paragraph) -> float | None:
    """A paragraph's line spacing, as a multiple of its own type size.

    Measured from the baselines the document actually used. Line spacing is
    typography like any other -- a double-spaced draft arrives single-spaced
    and a page of it no longer looks like the page -- and nothing else in the
    output carries it, because a destination applies its own default.
    """
    if len(p.lines) < 2:
        return None
    steps = [
        b.bbox[1] - a.bbox[1]
        for a, b in zip(p.lines, p.lines[1:])
        if b.bbox[1] - a.bbox[1] > 0
    ]
    sizes = [r.size for l in p.lines for r in l.runs if r.size]
    if not steps or not sizes:
        return None
    ratio = statistics.median(steps) / statistics.median(sizes)
    if not LEADING_DEFAULT < ratio <= LEADING_MAX:
        return None
    return ratio


def _state_defaults(style: dict[str, str], block) -> None:
    """Say the things a destination would otherwise take from the cursor.

    A pasted fragment inherits every property the markup is silent about, from
    whatever the insertion point happens to be carrying -- so a document set in
    roman, black and ranged left arrives bold, red and centred if that is what
    the caret was sitting in. Weight and slant were already stated for exactly
    this reason (see `_run_style`); this is the rest of the same list, and it is
    stated on the block, which is where the destination applies what it
    inherited.

    `text-decoration` is withheld from a block that contains an underline of its
    own, because the underline is drawn by a `<u>` inside it and no importer
    should be given the chance to read the two as a contradiction.

    **Only properties of the characters belong here.** `text-align:left` was
    added alongside them on 2026-08-07 and taken out the same day: `_alignment`
    returns "" on purpose when the document states no alignment, and defaulting
    it asserted a position that was never measured. Rendered geometry was
    pixel-identical with and without it, so it bought nothing even where it was
    true -- and the user reported a section rule moving in Google Docs on the
    build that introduced it. Whatever Docs did with it, an unmeasured claim
    about position is not ours to make (C14, and the résumé case's "no line is
    placed by an indent").
    """
    if not any(getattr(r, "underline", False) for r in getattr(block, "runs", [])):
        style.setdefault("text-decoration", "none")


def _first_line_indent(p: Paragraph) -> float:
    """How far the first line starts right of the lines under it.

    A book or a TeX handout opens every paragraph with a first-line indent of
    an em or so; measured as the paragraph's left edge (the minimum over its
    lines) it vanished, and "We do make one request" pasted flush with the
    paragraph above it. Only a positive indent, and only where the lines
    under it agree on a left edge: a hanging first line is a list body and
    is handled as one, and a paragraph whose later lines wander is not
    stating an indent. Two lines at least -- one line has nothing to be
    indented from.
    """
    lines = [l for l in p.lines if l.runs and l.text.strip()]
    if len(lines) < 2:
        return 0.0
    top = lines[0].bbox[1]
    size = max((r.size for r in p.runs if r.text.strip()), default=10.0)
    first = [l for l in lines if abs(l.bbox[1] - top) <= 0.5 * size]
    rest = [l for l in lines if l not in first]
    if not rest:
        return 0.0
    rest_left = [l.bbox[0] for l in rest]
    if max(rest_left) - min(rest_left) > max(2.0, 0.2 * size):
        return 0.0
    indent = min(l.bbox[0] for l in first) - min(rest_left)
    return indent if indent > max(4.0, 0.3 * size) else 0.0


def _paragraph_html(
    p: Paragraph,
    left_origin: float,
    scale: float = 1.0,
    shading: "Shading | None" = None,
    right_edge: float | None = None,
    centred: bool = False,
) -> str:
    runs = p.runs
    base = _dominant(runs, scale)
    style = dict(base)
    style["margin"] = "0 0 0.35em 0"
    if (leading := _leading(p)) is not None:
        style["line-height"] = f"{leading:.2f}"
    background = shading.behind(_box(p.lines)) if shading else None
    if background is not None:
        style["background-color"] = f"#{background:06x}"

    # Inside a table cell the container's width is not known, so symmetry
    # against margins cannot be measured -- but it does not have to be.
    align = (
        _alignment(p, left_origin, right_edge)
        if right_edge is not None
        else ("center" if centred else "")
    )
    if align:
        style["text-align"] = align
    else:
        indent = min((l.bbox[0] for l in p.lines), default=left_origin) - left_origin
        if indent > 4:
            # Points, which is the unit the geometry is measured in. Written as
            # `px` it came out a quarter short of where the document put it.
            # Scaled with the type, because the RTF copy is pre-divided by the
            # same factor AppKit's importer will multiply back in.
            style["margin-left"] = f"{indent * scale:.0f}pt"
        if (first := _first_line_indent(p)) > 0:
            style["text-indent"] = f"{first * scale:.0f}pt"

    _state_defaults(style, p)
    inner = _shade(_inline(_line_pairs(p.lines), base, scale), background)
    return f"<p{_style_attr(style)}>{inner}</p>"


def _cell_html(
    cell: list[Line],
    ruled: bool,
    scale: float = 1.0,
    shading: "Shading | None" = None,
    row_box=None,
    marks=None,
    column_right: float | None = None,
    colspan: int = 1,
    width: float | None = None,
    nowrap: bool = False,
    column_centred: bool = False,
    layout: str = "",
    frame: tuple[int, str] | None = None,
    aside: tuple[float, int] | None = None,
) -> tuple[str, str, str, str]:
    """One cell. Returns (html, plain text, characters dropped, markers added).

    `aside` is (padding-left in pt, rowspan) for the one borderless cell that
    holds the text a page sets beside a drawn table (`Table.beside`): the
    padding is the white the page leaves between the table's edge and the text,
    and the cell spans every row so the text stands beside the whole table.

    `frame` is (colour, sides) when the table sits in a drawn box: the box's
    border is drawn on this cell's outer edges only ("tblr" letters), never
    between cells -- a callout's badge and text share one frame.

    A cell is a document. Concatenating its lines into one string was fine while
    cells held a date or an amount, and wrong the moment one held a bulleted
    list: three items arrived as one paragraph with three unrenderable
    private-use glyphs collected at its front. The same paragraph and list
    recovery the page gets is applied inside the cell, because the same
    typography is what is in there.
    """
    from .structure import body_size, build_paragraphs

    style = {
        "padding": "3px 6px",
        "vertical-align": "top",
    }
    # Stated either way. A banded table draws its rows in colour and has no
    # rules at all, and saying nothing about its borders is not the same as
    # saying it has none: the destination supplies its own default and the
    # table arrives ruled, which is a grid the document never drew.
    style["border"] = "1px solid #808080" if ruled else "hidden"
    # A layout column claims a position: its first cell opens at the margin
    # and its last closes on it (`_edge_padding`).
    if layout:
        style["padding-top"] = style["padding-bottom"] = "0"
        if layout in ("first", "only"):
            style["padding-left"] = "0"
        if layout in ("last", "only"):
            style["padding-right"] = "0"
    if aside is not None:
        # Left `none`, the other three `hidden`: under border-collapse hidden
        # wins every conflict, which is wanted against the table's own outer
        # border above, right of and below this cell, and would erase the drawn
        # table's right edge, which this cell's left shares. Docs' own form
        # states each side as none (`gdocs.table`).
        style["border-left"] = "none"
        style["border-top"] = style["border-right"] = style["border-bottom"] = "hidden"
        style["padding-left"] = f"{aside[0]:.1f}pt"
        style["padding-top"] = "0"
    if frame:
        colour, sides = frame
        for letter, side in (("t", "top"), ("b", "bottom"), ("l", "left"), ("r", "right")):
            if letter in sides:
                style[f"border-{side}"] = f"1px solid #{colour:06x}"
        # A little air above and below, as the box has; sideways the cell
        # keeps what `_edge_padding` said, since stating a horizontal padding
        # here would be charged against a column measured without it.
        style["padding-top"] = style["padding-bottom"] = "3px"
    # An empty cell has no text to sit behind, so its own row's extent stands in.
    # A checkbox column is empty by design, and leaving it unpainted punched a
    # white hole through the middle of every banded row.
    background = (
        shading.behind(_box(cell, row_box)) if shading and (cell or row_box) else None
    )
    if background is not None:
        style["background-color"] = f"#{background:06x}"
    if nowrap:
        style["white-space"] = "nowrap"
    span = f' colspan="{colspan}"' if colspan > 1 else ""
    if aside is not None and aside[1] > 1:
        span += f' rowspan="{aside[1]}"'
    # Both spellings. Some importers read only the legacy attribute and some
    # only the style -- same doctrine as `border="0"` beside `border:hidden`.
    if width is not None:
        style["width"] = f"{width:.1f}%"
        span += f' width="{width:.0f}%"'
    if not cell:
        return f"<td{span}{_style_attr(style)}></td>", "", "", ""

    style.update(_dominant([r for l in cell for r in l.runs], scale))
    paragraphs = [
        p
        for p in build_paragraphs(cell, body_size(cell), marks, column_right)
        if p.text.strip()
    ]
    parts, texts, dropped, added, _ = _flow(
        paragraphs,
        scale,
        shading,
        min(l.bbox[0] for l in cell),
        None,
        centred=_centred_lines(cell) or column_centred,
    )
    return (
        f"<td{span}{_style_attr(style)}>" + "".join(parts) + "</td>",
        " ".join(t for t in texts if t),
        dropped,
        added,
    )


def _divider_html() -> str:
    """A rule between sections.

    `<hr>` rather than a styled border: it is the one element every destination
    already maps onto a horizontal line, and Google Docs discards block-level
    borders on paste. It contributes no characters, so the content check sees
    nothing at all.

    Google Docs was observed (2026-08-07) drawing a section rule starting well
    right of the heading above it, where WebKit draws it flush left. Note what
    that means: the shorthand below already sets the left margin to zero, so
    Docs is not filling in a value we left unsaid -- it is **overriding an
    explicit one**, which is the same behaviour as the box properties it
    discards on containers. Stating it harder cannot fix it; only not being a
    block-level container can. Unsolved.
    """
    return (
        '<hr style="border:none;border-top:1px solid #000000;'
        'width:100%;margin:0.15em 0 0.35em 0;padding:0">'
    )


def _wraps(cell: list[Line], right: float | None) -> bool:
    """Whether the document itself broke a line inside this cell."""
    from .structure import body_size, build_paragraphs

    return any(
        len(p.lines) > 1
        for p in build_paragraphs(cell, body_size(cell), None, right)
    )


def _centred_columns(t: Table) -> list[bool]:
    """Which columns the document centred, asked of the column not the cell.

    `_centred_lines` needs two lines that share a midpoint and disagree about
    their left edge. A cell often supplies neither: most cells of a reference
    column hold one line, and where they hold two the two are frequently the
    same width, so the left edges agree and the evidence cancels. The syllabus
    schedule's Text Reference column is centred throughout -- all 23 of its
    lines sit on 482.81 -- and asked cell by cell only 6 of 12 could tell,
    so half the column arrived centred and half flush left in one paste.

    The column knows what no cell in it can, which is the same argument
    `column_right` already makes about where a line was wrapped: alignment is
    set on the column, so that is the population to measure it over.

    Read as evidence a cell may *appeal to*, never as one that overrules it --
    a column whose entries are all one width says nothing either way, and a
    column of flush-left entries shares its left edge and so answers no.
    """
    return [
        _centred_lines([l for row in t.cells if col < len(row) for l in row[col]])
        for col in range(t.n_cols)
    ]


def _unwrapped_columns(t: Table, column_right: list[float]) -> list[bool]:
    """Which columns the document never wrapped, and so must not wrap here.

    The destination is narrower than the page, and the type does not shrink with
    it -- so a column that fitted its entries on one line in the document may
    not fit them in the paste. In the ILTM programme the times column arrived
    with every "10.00 - 10.20" broken over two lines while the brand beside it
    stayed on one, and six times no longer stood beside six press conferences.

    The document's own priority settles it, and this is the same argument
    `_aligned_rows_html` makes for a right-hand stop: it put the entry on one
    line and let the running text beside it wrap. So a column gives way only if
    there is running text beside it to give way *to* -- some other column of the
    same table that the document did wrap. Without that, nothing is claimed and
    nothing is nowrapped, which is why this needs no threshold on how narrow a
    column has to be before it counts as the minor one.
    """
    if t.n_cols < 2:
        return []
    unwrapped = [
        not any(
            _wraps(row[col], column_right[col] if col < len(column_right) else None)
            for row in t.cells
            if col < len(row) and row[col]
        )
        for col in range(t.n_cols)
    ]
    return unwrapped if not all(unwrapped) else [False] * t.n_cols


def _table_html(
    t: Table,
    scale: float = 1.0,
    shading: "Shading | None" = None,
    span: float | None = None,
    left_origin: float | None = None,
) -> tuple[str, str, str, str]:
    """A table, and the tab-separated form of the same cells.

    Both are built from one pass so the two representations cannot drift: the
    plain form is what a spreadsheet receives, and it has to say exactly what
    the rich one says.
    """
    # Borders are drawn only where the document drew them. A banded table carries
    # its rows as colour; ruling it as well would add a grid it does not have.
    ruled = t.method not in ("banded", "columns")
    # Where each column ends, over the whole table. A cell's own lines cannot
    # say: the longest of them defines the edge and so is flush with it by
    # construction, which reads as a line the page broke. The column wraps every
    # cell in it at one edge, and that is the edge a line was measured against.
    column_right = [
        max((l.bbox[2] for row in t.cells if col < len(row) for l in row[col]),
            default=0.0)
        for col in range(t.n_cols)
    ]
    if t.method == "columns" and t.widths and t.bbox[2] > t.bbox[0]:
        # A layout column's edge is the corridor beside it, which is measured;
        # its own widest line is flush with itself, and three grade ranges of
        # one width fused into a paragraph judged against that.
        edge, width = t.bbox[0], t.bbox[2] - t.bbox[0]
        column_right = []
        for share in t.widths:
            edge += width * share / 100.0
            column_right.append(edge)
        # The last column's edge is the region's own -- its widest line, flush
        # by construction, so "Springfield, Illinois 62704" fuses with "United
        # States" under it. Judging it against the selection's margin instead
        # was tried 2026-08-16 and split every wrapped last column that
        # really is narrower than the page (the syllabus's OFFICE HOURS, the
        # I-20's "ACADEMIC AND LANGUAGE", the CXO brief's callouts). Open.
    nowrap = _unwrapped_columns(t, column_right)
    centred = _centred_columns(t)
    # Text set beside the table takes one extra column; the drawn columns keep
    # their drawn shares of the drawn width, re-expressed as shares of the whole.
    widths = list(t.widths)
    beside_share = None
    if t.beside and t.beside_right > t.bbox[2] > t.bbox[0]:
        drawn = t.bbox[2] - t.bbox[0]
        whole = t.beside_right - t.bbox[0]
        if not widths or len(widths) != t.n_cols:
            widths = [100.0 / max(t.n_cols, 1)] * t.n_cols
        widths = [w * drawn / whole for w in widths]
        beside_share = (t.beside_right - t.bbox[2]) / whole * 100.0

    def beside_cell():
        return _cell_html(
            t.beside, False, scale, shading, None, t.marks, t.beside_right,
            1, beside_share,
            aside=((t.beside_x0 - t.bbox[2]) * scale, len(t.cells)),
        )

    rows, lines = [], []
    dropped = added = ""
    for i, row in enumerate(t.cells):
        box = _box([l for cell in row for l in cell])
        # A row the document drew no divider through, holding text in one column
        # only, is one cell across the grid. Emitted as a cell plus empty
        # neighbours it arrives boxed -- a border the page never drew -- and the
        # destination sizes the columns around content that is not there.
        occupied = [c for c in row if c]
        if i < len(t.merged) and t.merged[i] and len(occupied) == 1 and len(row) > 1:
            html, text, drop, add = _cell_html(
                occupied[0], ruled, scale, shading, box, t.marks, None, len(row)
            )
            cells, texts = [html], [text.strip()]
            dropped += drop
            added += add
            if i == 0 and beside_share is not None:
                html, text, drop, add = beside_cell()
                cells.append(html)
                texts.append(text.strip())
                dropped += drop
                added += add
            rows.append("<tr>" + "".join(cells) + "</tr>")
            lines.append("\t".join(texts))
            continue
        cells = []
        texts = []
        for col, cell in enumerate(row):
            layout = ""
            if t.method == "columns":
                layout = ("only" if len(row) == 1 else "first" if col == 0
                          else "last" if col == len(row) - 1 else "between")
            frame = None
            if t.border is not None:
                sides = ("t" if i == 0 else "") + ("b" if i == len(t.cells) - 1 else "")
                sides += ("l" if col == 0 else "") + ("r" if col == len(row) - 1 else "")
                frame = (t.border, sides)
            html, text, drop, add = _cell_html(
                cell, ruled, scale, shading, box, t.marks,
                column_right[col] if col < len(column_right) else None,
                1,
                widths[col] if col < len(widths) else None,
                col < len(nowrap) and nowrap[col],
                col < len(centred) and centred[col],
                layout,
                frame,
            )
            cells.append(html)
            texts.append(text.strip())
            dropped += drop
            added += add
        if i == 0 and beside_share is not None:
            html, text, drop, add = beside_cell()
            cells.append(html)
            texts.append(text.strip())
            dropped += drop
            added += add
        rows.append("<tr>" + "".join(cells) + "</tr>")
        lines.append("\t".join(texts))
    style = {"border-collapse": "collapse", "margin": "0 0 0.5em 0"}
    if not ruled:
        style["border"] = "hidden"
    # How wide the document drew the grid is part of the grid. Sized by content
    # instead, a full-width banded table arrives as a narrow column of rows that
    # matches nothing on the page it came from.
    indent = (
        t.bbox[0] - left_origin
        if left_origin is not None and t.bbox[0] - left_origin > 1.0
        else 0.0
    )
    if t.method == "columns" and t.bbox[2] > t.bbox[0]:
        # In points, not as a share of the selection. The type does not
        # shrink with the destination, so a region 132pt wide on the page
        # needs 132pt at the destination, whatever share of the page it was:
        # as 24% of a 468pt body the invoice's "Date of issue" / "June 11,
        # 2026" pair got 56pt a cell and every word in it wrapped, with the
        # whole page empty to its right. Capped at what is left of the body
        # beyond the indent -- a wider region cannot be given more.
        room = max(DEST_BODY_PT - indent, 0.0)
        style["width"] = f"{min(t.bbox[2] - t.bbox[0], room) * scale:.1f}pt"
    elif span and span > 0 and t.bbox[2] > t.bbox[0]:
        right = t.beside_right if beside_share is not None else t.bbox[2]
        style["width"] = f"{min(100.0, (right - t.bbox[0]) / span * 100):.0f}%"
    if indent:
        style["margin-left"] = f"{indent * scale:.1f}pt"
    return (
        f'<table border="{1 if ruled else 0}"{_style_attr(style)}>'
        + "".join(rows)
        + "</table>",
        "\n".join(lines),
        dropped,
        added,
    )


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


# AppKit's HTML importer reads a CSS point as a CSS pixel, inflating every size
# by 96/72 on the way into RTF. The clipboard HTML must stay correct for
# destinations that get this right, so the RTF is built from a separate copy with
# sizes pre-divided by the same factor, landing back at the true size.
RTF_SIZE_SCALE = 72.0 / 96.0


def _consume(pairs: list[tuple], count: int) -> tuple[list[tuple], str]:
    """Drop the first `count` characters from a (run, text) sequence."""
    out: list[tuple] = []
    dropped = ""
    remaining = count
    for run, text in pairs:
        if remaining <= 0:
            out.append((run, text))
        elif len(text) <= remaining:
            dropped += text
            remaining -= len(text)
        else:
            dropped += text[:remaining]
            out.append((run, text[remaining:]))
            remaining = 0
    return out, dropped


def _stop_row(p) -> bool:
    """Whether this paragraph is one visual line arranged to tab stops.

    Every piece shares the baseline and every gap is too wide to be word
    spacing -- the same two tests that split the line into pieces to begin
    with, so nothing qualifies here that was not set to a stop by the author.
    A formula's abutting glyphs fail `set_apart`; a wrapped paragraph's lines
    fail `same_visual_line`.
    """
    from .structure import same_visual_line, set_apart

    if not isinstance(p, Paragraph) or p.kind == "listitem":
        return False
    if len(p.lines) < 2:
        return False
    pieces = sorted(p.lines, key=lambda l: l.bbox[0])
    return all(
        same_visual_line(prev, line) and set_apart(prev, line)
        for prev, line in zip(pieces, pieces[1:])
    )


# Two stops closer than this are the same column; an indent or overhang
# smaller than this is not worth a cell of its own.
STOP_COL_TOL = 4.0

# The width Google Docs gives a pasted body: US Letter inside 1in margins.
DEST_BODY_PT = 468.0

# White that two cells set side by side must have between them, in ems. Far
# below `TAB_STOP_MIN_EMS`, because a row admitted by `_fits_grid` is precisely
# one whose gap is *not* wide enough to be a stop -- this only asks that the two
# do not touch. See `_fits_grid` for the measurements either side of it.
CELL_MIN_GAP_EMS = 1.0


def _row_groups(pieces: list[Line], grid: list[float]) -> list[list[Line]]:
    """A row's pieces gathered into the cells they belong to.

    A cell begins where the author set a stop, and nowhere else -- `set_apart`,
    the same test that made these separate pieces to begin with, so a genuine
    stop row still gets one cell per piece -- **or** where the block has already
    stated a column and the piece opens at it. That second clause is the whole
    of the syllabus fix: "Howard Keck Hall 100" reaches to within 21.7pt of the
    297.6 that three other rows put a piece at, too close to count as a stop on
    its own, and it is the column that says the text beside it is another cell
    rather than the next few words.
    """
    groups: list[list[Line]] = []
    for piece in pieces:
        opens_column = any(
            abs(piece.bbox[0] - stop) <= STOP_COL_TOL for stop in grid[1:-1]
        )
        if groups and not (opens_column or set_apart(groups[-1][-1], piece)):
            groups[-1].append(piece)
        else:
            groups.append([piece])
    return groups


def _fits_grid(p, grid: list[float] | None) -> bool:
    """A row that opens at a column the block already states, on its own too narrow.

    `_stop_row` asks each row in isolation, so whether its pieces are cells
    depends on how long its own left-hand text happens to be. On the STAT 310
    syllabus that is the whole defect: three rows put a piece at exactly 297.6
    and are read as two cells, while "CLASS LOCATION: Howard Keck Hall 100"
    reaches to within 21.7pt of the same 297.6 -- under the 27.25 a gap needs to
    be a stop -- so its row is emitted as running text and the room name fuses
    into "Howard Keck Hall 100 DROP-IN STUDY".

    A column is a property of the block, not of the row. Once the rows that do
    qualify have stated one, a row with a piece *at* it belongs to it, and no
    new tolerance is involved: the piece starts at the stated column or it does
    not. The line must still be one visual line -- a wrapped paragraph whose
    second line happens to begin at a column is not a row of cells.
    """
    from .structure import same_visual_line

    if not isinstance(p, Paragraph) or p.kind == "listitem" or not grid:
        return False
    if len(p.lines) < 2:
        return False
    pieces = sorted(p.lines, key=lambda l: l.bbox[0])
    if not all(
        same_visual_line(prev, line) for prev, line in zip(pieces, pieces[1:])
    ):
        return False
    # Every cell of the row must open somewhere the block states -- its left
    # margin, or one of its columns. "A piece lands on a column" alone is far
    # too weak: a formula sheet's glyphs are scattered across the width, so one
    # of them falls within 4pt of any position you care to name, and admitting
    # those rows chopped `u_n = ar^(n-1)` into seven cells. Being *entirely*
    # explained by the columns is what a row of a table is.
    interior = grid[1:-1]
    if not interior:
        return False
    groups = _row_groups(pieces, grid)
    if len(groups) < 2:
        return False
    # Two cells set side by side do not touch, and cannot overlap. A formula
    # sheet's fragments do both -- measured on 0606_w22_qp_11 p2, the gaps
    # between the groups of one admitted row are 0.4, **-10.2**, 34.7 and 0.0,
    # a negative one meaning the next group starts left of where the last ended.
    # Every row that should be admitted clears a character's width: the
    # syllabus at 2.0 and 7.8, a mark scheme's glossary at 1.6 and 1.9.
    for prev, group in zip(groups, groups[1:]):
        em = max(prev[-1].size, group[0].size, 1.0)
        if group[0].bbox[0] - prev[-1].bbox[2] < em * CELL_MIN_GAP_EMS:
            return False
    opens_at = [group[0].bbox[0] for group in groups]
    return all(
        abs(x - grid[0]) <= STOP_COL_TOL
        or any(abs(x - stop) <= STOP_COL_TOL for stop in interior)
        for x in opens_at
    ) and any(
        any(abs(x - stop) <= STOP_COL_TOL for stop in interior) for x in opens_at
    )


def _row_spacing(rows: list[list[Line]]) -> dict[int, float]:
    """The white above each row, beyond the run's own usual -- see `_extra_space`.

    A run of rows is one table, so the gap a form draws between two groups no
    longer falls between two blocks and `spaced()` has nothing to write it on:
    it hands the space to the paragraph *before* a table, and inside a table
    there is no paragraph. The Singapore arrival card separates its groups with
    19pt where its usual gap is 4, and every one of those breaks disappears the
    moment its rows share a table.

    Written as the cell's own top padding rather than as a margin on the row or
    the table: Google Docs discards box properties on a container, and vertical
    padding is the one thing it demonstrably does honour -- its own 5pt default
    is what `_edge_padding` exists to switch off.
    """
    spans = [
        (min(p.bbox[1] for p in pieces), max(p.bbox[3] for p in pieces))
        for pieces in rows
    ]
    gaps = {
        i: spans[i][0] - spans[i - 1][1]
        for i in range(1, len(rows))
        if spans[i][0] - spans[i - 1][1] >= 0
    }
    if not gaps:
        return {}
    usual = statistics.median(gaps.values())
    sizes = [p.size for pieces in rows for p in pieces if p.size]
    body = statistics.median(sizes) if sizes else 11.0
    floor, ceiling = body * SPACE_MIN_EMS, body * SPACE_MAX_EMS
    return {
        i: min(gap - usual, ceiling)
        for i, gap in gaps.items()
        if gap - usual >= floor
    }


def _edge_padding(first: bool, last: bool, top: float = 0.0) -> dict[str, str]:
    """Zero padding on the edges that carry a claim, silence between columns.

    Google Docs charges a pasted table for the cell padding it is told to drop.
    Measured in Docs, 2026-08-07, on a two-column row in a 468pt body:

        padding:0 on every cell        table  456.75pt   (11.25pt short)
        zero on the outer edges only   table  466.8pt
        no padding stated at all       table  468pt, text inset 5pt each side

    Docs honours `padding:0` when it *draws* the cell -- the text does sit
    flush -- but it has already taken the padding out of the width it gives the
    table, so the whole grid ends short of the margin. That is what put every
    date on the résumé about two characters left of the bullets beside them,
    while the left column stayed flush: the right-hand stop *is* the table's
    right edge, so the table's missing width comes off the stop.

    So state zero only where a position is being claimed -- the row opens at the
    selection's left margin and the right-hand stop is its right margin -- and
    say nothing about the space between two columns, which no measurement is
    being made of and which each destination may set as it likes. Top and bottom
    are stated because they cost no width and Docs' own 5pt would otherwise
    spread every row of an entry apart (the same symptom as mistake 8).
    """
    padding = {
        "padding-top": f"{top:.1f}pt" if top > 0 else "0",
        "padding-bottom": "0",
    }
    if first:
        padding["padding-left"] = "0"
    if last:
        padding["padding-right"] = "0"
    return padding


def _stop_grid(
    rows: list[list[Line]], left: float, right: float, band: bool = False
) -> list[float]:
    """The shared column boundaries of a run of stop rows.

    `band`: the rows are a level side-by-side region measured over its own
    extent (`Table.method == "rows"`), where a last piece reaching the region's
    edge while opening at a stop other rows open at merely fills its column
    (see below). Applied to every stop row it changes 103 corpus pages on
    ⌥⇧C, unread, so it is confined to the band form for now.

    A piece's left edge is its stop -- *unless* the piece is set against the
    right margin, in which case its stop is the margin and its left edge is
    merely wherever that much text happened to begin. A tab stop is a position
    the author set once; the résumé's dates all end at 578.9 and begin at seven
    different places between 485.7 and 535.0, purely because they are seven
    different lengths. Reading every stop as a left stop turned one right-hand
    stop into seven columns, and the destination then placed each date by its
    own column rather than by the margin they share -- "May 2029" further right
    than the date below it.

    So every right-set piece shares one column, opened at the leftmost of their
    starts so the longest of them still fits. Stops within a tolerance of each
    other are one column anyway -- Word quantises them identically, and treating
    near-equal stops as distinct gives every row a lattice of its own.
    """
    span = max(right - left, 1.0)
    flush = max(6.0, span * 0.02)
    stops: list[float] = []
    right_set: list[float] = []

    def note(x: float) -> None:
        if not any(abs(x - s) <= STOP_COL_TOL for s in stops):
            stops.append(x)

    reaching: list[float] = []
    for pieces in rows:
        for i, piece in enumerate(pieces):
            x = piece.bbox[0]
            if i == 0 and x - left <= max(STOP_COL_TOL, span * 0.02):
                continue  # flush with the margin: no leading indent column
            if i == len(pieces) - 1 and piece.bbox[2] >= right - flush:
                reaching.append(x)
                continue
            note(x)
    # A last piece reaching the margin is right-set -- unless it opens at a
    # stop other pieces open at, in which case it merely fills its column (the
    # same distinction `_aligned_rows_html` draws for alignment). Read as
    # right-set, the chemistry syllabus's "Questions will be based on the
    # experimental skills", filling the right card's column to the edge, took
    # the "20%" beside "40 marks" into its family, opened the shared column at
    # its own start, and left the "20%" a column of zero width -- wrapped onto
    # a line of its own in Docs.
    for x in reaching:
        if band and any(abs(x - s) <= STOP_COL_TOL for s in stops):
            continue
        right_set.append(x)
    # A family, or nothing. Two rows ending on the same margin while starting
    # in different places is a stop the author set; one row ending there may
    # only be a piece long enough to reach it, and there is nothing to be
    # ragged against anyway. Same test as `_one_off` makes of an underline, for
    # the same reason: what a single piece of ink means cannot be read off that
    # piece. Measured over the corpus, 66 of 88 are families; of the 22 that
    # are not, 2 would have opened a shared column over half the width.
    if len(right_set) >= 2:
        note(min(right_set))
    elif right_set:
        note(right_set[0])
    return [left] + sorted(stops) + [right]


def _right_set_columns(
    rows: list[list[Line]], grid: list[float], left: float, right: float
) -> set[float]:
    """The stops of `grid` whose pieces the document sets against the right
    margin -- so a piece that merely *fills* such a column is right-set too.
    Returned as positions, not indices: `_clear_of_text` prunes each table's
    grid separately, so an index means different things in different tables.

    Whether a piece is set to a right-hand stop cannot always be read off the
    piece: the widest date of a résumé opens the shared right-hand column by
    construction (that column is opened at the leftmost right-set start,
    `_stop_grid`) and also reaches the margin, so it looks exactly like a cell
    of running text that happens to fill its column. In the HTML the two read
    identically -- both refuse to wrap and the table's widths give way -- but
    Google Docs' own form (`gdocs.stop_rows`) turns the alignment into a real
    tab stop, and a *left* stop at 73% of a 468pt body has 127pt of room for a
    145pt date: "May 2029 (Expected Graduation)" broke over two lines with the
    tail on the left margin, on the one route built to carry tab stops.

    The column knows what the cell cannot, as with `_centred_columns`: a stop
    the author set once is used on every row, and on the other rows the text
    starts mid-column and ends on the margin. A column is right-set when at
    least two rows end their last cell on the margin there and at least one of
    them starts clear of the column's own stop -- the same family-of-two rule
    `_stop_grid` uses to open the column at all. A column of running text that
    wraps (the syllabus's TAs / OFFICE HOURS / DROP-IN cells) fills its column
    on every row and never starts mid-column, so it stays left-set.
    """
    if len(grid) < 3:
        return set()
    span = max(right - left, 1.0)
    flush = max(6.0, span * 0.02)
    members: dict[int, int] = {}
    strict: set[int] = set()
    for pieces in rows:
        groups = _row_groups(pieces, grid)
        if not groups:
            continue
        last = _Group(groups[-1])
        if last.bbox[2] < right - flush:
            continue
        column = min(range(len(grid) - 1), key=lambda i: abs(grid[i] - last.bbox[0]))
        if column == 0:
            continue  # a full-width line is not set to a stop
        members[column] = members.get(column, 0) + 1
        if last.bbox[0] - grid[column] > STOP_COL_TOL:
            strict.add(column)
    return {grid[c] for c, n in members.items() if n >= 2 and c in strict}


class _Group:
    """Pieces of one row that share a column, standing in for a single piece.

    Carries the union of their boxes and all their runs, so every test below --
    which column it opens at, whether it reaches the right margin, how wide it
    is -- reads the same as it does of one piece.
    """

    __slots__ = ("lines", "bbox", "runs", "size")

    def __init__(self, lines: list[Line]) -> None:
        self.lines = lines
        self.bbox = (
            min(l.bbox[0] for l in lines),
            min(l.bbox[1] for l in lines),
            max(l.bbox[2] for l in lines),
            max(l.bbox[3] for l in lines),
        )
        self.runs = [r for l in lines for r in l.runs]
        self.size = max(l.size for l in lines)


def _clear_of_text(grid: list[float], rows: list[list[Line]]) -> list[float]:
    """Drop boundaries that a piece of these rows runs straight through.

    A column boundary is a line you could rule down the page without cutting a
    word in half. Nothing in the old grid tested that, and on the STAT 310
    syllabus it is the whole difference between two columns and six: the bullet
    "• Mon, 3:30-5:00pm" hangs 6.8pt right of the 297.6 that `TAs:`,
    `OFFICE HOURS:` and `DROP-IN STUDY:` all open at, which is past
    `STOP_COL_TOL`, so 304.4 was recorded as a column of its own. Measured over
    that section: 297.6 is crossed by nothing, while 304.4 is crossed by three
    pieces, 321.9 by four and the two indent stops by five and six.

    A crossing alone does not condemn a boundary, and two weaker forms of this
    were built and measured before this one. **Dropping every crossed boundary**
    cost the remittance stub the column its four amounts sit at -- one long
    "$ ______________" spans it, as a cell with a colspan is entitled to -- and
    every figure came out in a cell of zero width. **Keeping any boundary two
    rows open at** let the bullet through, because a run is often only two rows
    long and one opening against one crossing is a tie.

    So the test is *near-duplication*, which is what the case actually is: a
    boundary is dropped only when another boundary within one em is opened by
    at least as many rows and crossed by fewer. 304.4 is 6.8pt from 297.6, is
    opened by the same one row and crossed by one more, so it is the worse
    description of the same column. Nothing on an exam cover page has a
    neighbour like that, which is what the weaker forms got wrong there.

    So the bullet needs no special case -- 304.4 is simply not a legal boundary,
    and the row falls back to the nearest one that is.

    Pruned against the rows of *this* run, never against the selection. The
    candidate stops are still measured over every stop row there is, which is
    what keeps one stop used six times from becoming six columns; but whether a
    boundary is clear is a question about the rows it would divide. Over a whole
    page every candidate is crossed by the first full-width paragraph, and the
    Unit 1-7 block's own real column dies with them.
    """
    sizes = [piece.size for pieces in rows for piece in pieces if piece.size]
    em = statistics.median(sizes) if sizes else 11.0
    tally = {}
    for x in grid[1:-1]:
        crossed = sum(
            any(piece.bbox[0] < x < piece.bbox[2] for piece in pieces)
            for pieces in rows
        )
        opened = sum(
            any(abs(piece.bbox[0] - x) <= STOP_COL_TOL for piece in pieces)
            for pieces in rows
        )
        tally[x] = (crossed, opened)

    def duplicates(x: float) -> bool:
        crossed, opened = tally[x]
        if not crossed:
            return False
        return any(
            y != x
            and abs(y - x) <= em
            and tally[y][1] >= opened
            and tally[y][0] < crossed
            for y in tally
        )

    interior = [x for x in grid[1:-1] if not duplicates(x)]
    return [grid[0]] + interior + [grid[-1]]


def _aligned_rows_html(
    paragraphs: list[Paragraph],
    scale: float,
    shading: "Shading | None",
    left: float | None = None,
    span: float | None = None,
    grid: list[float] | None = None,
    right_set: set[float] | None = None,
    width_pt: float | None = None,
    indent_pt: float = 0.0,
) -> str:
    """Lines arranged to tab stops, reproduced at the document's own stops.

    `width_pt`: the table's width in points instead of the whole line -- a
    level side-by-side region (`Table.method == "rows"`) is measured over its
    own extent and drawn at its own width, indented `indent_pt`, so a region
    narrower than the page does not spread across it.

    A tab stop has no inline equivalent that survives a paste -- a literal tab
    advances to wherever the destination's default stops happen to sit, which
    put "Qty" a couple of words after "Description" instead of two thirds of
    the way across the page. The stop's *position* is part of the geometry, so
    each line becomes one borderless row whose cells carry the document's own
    column extents as percentages, which scale to whatever width the
    destination gives the text.

    Consecutive ones share a single table, the way consecutive list items share
    a single list. Two tables in a row cannot sit next to each other in Google
    Docs -- it separates every adjacent pair with a paragraph of its own -- so an
    employer and its dates arrived a blank line above the job title they belong
    with. One table is also the truer reading: the pieces are set to the same
    stops, and one table is what holds them to one set of columns.
    """
    rows = [sorted(p.lines, key=lambda l: l.bbox[0]) for p in paragraphs]
    if left is None or not span:
        # Degraded call (a mutation, or a caller without the selection's
        # extent): judge proportions against the group's own extent.
        left = min(piece.bbox[0] for pieces in rows for piece in pieces)
        span = max(piece.bbox[2] for pieces in rows for piece in pieces) - left
    right = left + max(span, 1.0)
    # The caller's grid when it has one: it was measured over every stop row in
    # the selection, and a stop the document uses six times must not become six
    # different columns.
    if grid is None:
        grid = _stop_grid(rows, left, right, band=width_pt is not None)
    grid = _clear_of_text(grid, rows)
    flush = max(6.0, span * 0.02)
    if right_set is None:
        right_set = _right_set_columns(rows, grid, left, right)

    def column_of(x: float) -> int:
        # Never the last entry: that is the right margin, which is where a
        # piece *ends*, never where one starts. "May 2029" begins 43pt from the
        # margin and 49pt from its own column's stop, so nearest-of-all put it
        # in a column of zero width and gave its whole row to the text beside
        # it. A stop is one of the boundaries content opens at.
        return min(range(len(grid) - 1), key=lambda i: abs(grid[i] - x))

    table_style = {
        "width": f"{width_pt:.1f}pt" if width_pt else "100%",
        # `auto`, not `fixed`. The columns are percentages of whatever width the
        # destination gives the table, but the *type* does not shrink with them:
        # a page set 612pt wide, pasted into a body two thirds of that, has
        # every column a third too narrow at full type size. Under `fixed` the
        # declared width is a ceiling, so "Houston, TX" -- one line at the right
        # margin of the résumé it was set on -- arrived broken over two, and so
        # did every date beside it. Under `auto` the declared widths still stand
        # wherever they fit, and where they cannot the stop gives way rather
        # than the line, which is the document's own priority: it put the entry
        # on one line and let the running text beside it wrap.
        "table-layout": "auto",
        "border-collapse": "collapse",
        # `hidden`, not `none`: under border-collapse the two are not
        # equivalent. `none` is the weakest value in conflict resolution and
        # loses to whatever the destination applies by default, which is how a
        # dozen right-set values on a remittance stub arrived as a drawn grid
        # the document does not have. `hidden` wins over every other value.
        "border": "hidden",
        "margin": "0 0 0.15em 0",
    }
    if indent_pt > 1.0:
        table_style["margin-left"] = f"{indent_pt:.1f}pt"
    spacing = _row_spacing(rows)
    html_rows = []
    for row_index, every_piece in enumerate(rows):
        # A row admitted by `_fits_grid` was not set entirely to stops, so its
        # right-hand side arrives as several pieces -- "DROP-IN STUDY:
        # Peer-led," / "drop-in" / "study" / "ses-" -- separated by ordinary
        # word spacing. Each cell is one group of them.
        pieces = [_Group(group) for group in _row_groups(every_piece, grid)]
        top_pad = spacing.get(row_index, 0.0) * scale
        cells = []
        # Every piece of a stop row was a single line in the document --
        # `_stop_row` admits nothing else -- so none of them wants to break.
        # One of them has to be allowed to, because the destination is narrower
        # than the page they were set on while the type is not, and the running
        # text of the row is the piece that should absorb that. It is the widest
        # one: prose beside an entry always is. Measured over the corpus, 424 of
        # 1176 stop cells do not fit a Google Docs body; 372 of those are
        # entries -- dates, phone numbers, "12 Elm St." -- and only 52 are
        # the running text. Judging "entry" by right-set alone missed 72 of them.
        flows = max(pieces, key=lambda piece: piece.bbox[2] - piece.bbox[0])
        # Column index of each piece's stop, forced strictly increasing so a
        # rounding collision cannot produce an empty or negative span, and
        # capped so every remaining piece keeps a column of its own.
        bounds: list[int] = []
        for i, piece in enumerate(pieces):
            column = column_of(piece.bbox[0])
            lowest = bounds[-1] + 1 if bounds else 0
            highest = len(grid) - 1 - (len(pieces) - 1 - i)
            bounds.append(max(lowest, min(column, highest)))
        bounds.append(len(grid) - 1)
        for i, piece in enumerate(pieces):
            start = bounds[i]
            end = bounds[i + 1]
            if i == 0 and start > 0:
                width = (grid[start] - grid[0]) / span * 100
                lead = _style_attr(
                    {
                        "width": f"{width:.1f}%",
                        "border": "hidden",
                        **_edge_padding(first=True, last=False, top=top_pad),
                    }
                )
                cells.append(f'<td colspan="{start}"{lead}></td>')
            base = _dominant(piece.runs, scale)
            style = dict(base)
            # A piece set against the right margin is right-set; anywhere else
            # its stop is its left edge.
            # ...and only if it leaves slack on the left of its column. A piece
            # that both opens at its column and reaches the margin is not set
            # against the margin, it merely fills the column -- which is what
            # every row admitted by `_fits_grid` does, since its right-hand
            # cell is running text that wraps. Right-aligning those pushed
            # "OFFICE HOURS:" and "DROP-IN STUDY:" out to the right edge in
            # Google Docs while "TAs:" stayed at the column, so one column read
            # as three.
            # ...unless the *column* is one the document sets against the
            # margin (`_right_set_columns`): the résumé's widest date opens the
            # shared right-hand column by construction and fills it, and in
            # the HTML either alignment draws it identically -- but Docs' own
            # form makes a tab stop of it, and a left stop at 73% of the body
            # broke it over two lines.
            at_margin = i == len(pieces) - 1 and piece.bbox[2] >= right - flush
            align = (
                "right"
                if at_margin
                and (
                    piece.bbox[0] - grid[start] > STOP_COL_TOL
                    or any(abs(grid[start] - x) <= STOP_COL_TOL for x in right_set)
                )
                else "left"
            )
            width = (grid[end] - grid[start]) / span * 100
            style.update(
                {
                    "text-align": align,
                    "width": f"{width:.1f}%",
                    "border": "hidden",
                    # The row's first cell is the spacer when there is one.
                    **_edge_padding(
                        first=i == 0 and start == 0,
                        last=i == len(pieces) - 1,
                        top=top_pad,
                    ),
                }
            )
            # ...and a piece set flush against the right margin is an entry
            # whatever its width. The remittance stub's "$ ______________" is
            # both the widest piece of its row and plainly not the running text
            # of it, so width alone picked the wrong one to sacrifice.
            # Reaching the margin is what makes a piece an entry, and that is a
            # separate question from whether it is *set* against the margin --
            # a cell that fills its column reaches it without being right-set.
            # Only the second decides alignment; both still refuse to wrap.
            if piece is not flows or at_margin:
                style["white-space"] = "nowrap"
            background = shading.behind(piece.bbox) if shading else None
            if background is not None:
                style["background-color"] = f"#{background:06x}"
            inner = _shade(_inline(_line_pairs(piece.lines), base, scale), background)
            colspan = f' colspan="{end - start}"' if end - start > 1 else ""
            # The width as a legacy attribute as well as in CSS, for the same
            # reason `border="0"` is written beside `border:hidden`: some
            # importers read only the attribute. Google Docs was observed
            # (2026-08-07) sizing two consecutive stop-row tables independently
            # from their contents -- so a résumé's dates, declared at an
            # identical 26.8% in both tables and landing on the same pixel in
            # WebKit, arrived at two different right edges.
            cells.append(
                f'<td{colspan} width="{width:.0f}%"{_style_attr(style)}>{inner}</td>'
            )
        html_rows.append(f"<tr>{''.join(cells)}</tr>")
    # The legacy attributes as well as the style. Importers that predate CSS
    # border-collapse -- which includes more than one destination that matters
    # -- read only these, and a table is drawn bordered unless it says otherwise.
    #
    # `cellpadding="0"` keeps the space between two columns at nothing in a
    # browser and in AppKit's RTF importer, which is what it was always there
    # for. Google Docs ignores it outright -- measured 2026-08-07: a table
    # carrying `cellpadding="0"` and no CSS padding still arrives with Docs' own
    # 5pt on every cell edge -- so it is `_edge_padding` and not this that
    # decides where the row's outer edges land there.
    return (
        f'<table border="0" cellpadding="0" cellspacing="0"{_style_attr(table_style)}>'
        + "".join(html_rows)
        + "</table>"
    )


def _list_item_html(
    item: Paragraph, scale: float, shading: "Shading | None"
) -> tuple[str, str, str, str]:
    """One list item. Returns (html, plain text, characters dropped, marker added).

    A marker that is part of the text is removed, because the list markup draws
    one of its own and keeping both would show two bullets. Those characters are
    reported so the content check can account for them exactly rather than
    quietly tolerating a difference.

    The plain text keeps the enumeration the document used. A bullet may be
    normalised, since it says nothing beyond "this is an item"; a number may not,
    because "3." rendered as a bullet renumbers the document silently.
    """
    pairs = _line_pairs(item.lines)
    dropped = ""
    if not item.drawn_marker:
        pairs, dropped = _consume(pairs, marker_length(item.text))
    base = _dominant(item.runs, scale)
    style = dict(base)
    style["margin"] = "0 0 0.15em 0"
    # On the item as well as on the list. An importer that rebuilds a list item
    # by item reads it here and never looks at the `<ol>`; Google Docs numbers
    # correctly-nested levels `1. 2. 3.` regardless of what the `<ol>` says, so
    # every place the statement can be made is worth making it.
    if not item.drawn_marker:
        kind = marker_kind(item.marker)
        if kind != "bullet":
            letters = item.marker.strip("() .)")
            css = _OL_CSS[_OL_TYPE[kind]]
            if kind != "decimal" and letters[:1].isupper():
                css = css.replace("lower", "upper")
            style["list-style-type"] = css
    background = shading.behind(_box(item.lines)) if shading else None
    _state_defaults(style, item)
    inner = _shade(_inline(pairs, base, scale), background)
    plain = "".join(text for _, text in pairs).strip()
    lead = "•" if marker_kind(item.marker) == "bullet" else dropped.strip() or "•"
    # The text inside a paragraph of its own, carrying the same face. Word's
    # importer drops "Times New Roman" stated on a `<li>` -- and only that
    # face: Georgia and Menlo on the same `<li>` arrive, and so does Times New
    # Roman on a `<p>` inside it (measured 2026-08-16, eight spellings) -- so
    # every bulleted line of a Times document arrived in Word's default face
    # while the prose around it did not. Margins stay on the item; the
    # paragraph states none, or Word gives it its own.
    # The full character style, restated (a pasted fragment inherits what it
    # leaves unsaid), and the item's own margins: Word reads an item's spacing
    # off this paragraph and ignores the `<li>`'s.
    para = {k: v for k, v in style.items() if k != "list-style-type"}
    return (
        f"<li{_style_attr(style)}><p{_style_attr(para)}>{inner}</p></li>",
        f"{lead} {plain}",
        dropped,
        lead,
    )


# `<ol>` reproduces the sequence a document numbers with; it cannot reproduce
# the delimiter. "1)" and "(1)" therefore arrive as "1.", which is reported
# rather than left silent (SR-2).
_OL_TYPE = {"decimal": "1", "alpha": "a", "roman": "i"}

# The same thing said in CSS. Both are emitted, because destinations disagree
# about which one they read and neither is redundant: AppKit's importer honours
# the attribute, and Google Docs was observed (2026-08-07) to ignore it outright
# and number every level `1. 2. 3.` -- including levels the markup had correctly
# nested, so it is not deriving the style from the depth either. `list-style-type`
# is the modern spelling of the same statement and is the remaining thing that
# has not been tried.
_OL_CSS = {
    "1": "decimal",
    "a": "lower-alpha",
    "A": "upper-alpha",
    "i": "lower-roman",
    "I": "upper-roman",
}


def _with_list_style(style_attr: str, value: str) -> str:
    """Add `list-style-type` to an already-rendered style attribute."""
    if not style_attr:
        return f' style="list-style-type:{value}"'
    return style_attr[:-1] + f";list-style-type:{value}" + style_attr[-1]


def _list_html(
    items: list[Paragraph], bodies: list[str], style_attr: str
) -> tuple[str, str]:
    """Wrap rendered items in the list markup their markers call for."""
    kinds = {marker_kind(i.marker) for i in items if not i.drawn_marker}
    kind = kinds.pop() if len(kinds) == 1 else "bullet"
    if kind == "bullet" or any(i.drawn_marker for i in items):
        return f"<ul{style_attr}>" + "".join(bodies) + "</ul>", ""

    marker = items[0].marker
    letters = marker.strip("() .)")
    kind_char = _OL_TYPE[kind]
    if kind != "decimal" and letters[:1].isupper():
        kind_char = kind_char.upper()
    start = marker_value(marker)
    attrs = f' type="{kind_char}"' + (f' start="{start}"' if start != 1 else "")
    # Said twice, in the attribute and in CSS. A destination reads one or the
    # other and there is no way to know which from here.
    style_attr = _with_list_style(style_attr, _OL_CSS[kind_char])
    note = ""
    if not marker.strip().endswith("."):
        note = (
            f"list numbered {marker.strip()!r} is emitted as a plain ordered "
            "list; the delimiter style cannot survive a paste"
        )
    return f"<ol{attrs}{style_attr}>" + "".join(bodies) + "</ol>", note


def _nested_list_html(
    run: list[Paragraph],
    level: int,
    scale: float,
    shading: "Shading | None",
    above: dict[int, float] | None = None,
) -> tuple[str, list[str], str, str, list[str]]:
    """One list and everything nested inside it.

    A deeper item goes *inside* the `<li>` above it rather than after it, which
    is the only thing that tells a destination how deep it is. Google Docs
    ignores `type="a"` on a pasted `<ol>` and numbers by level instead -- its
    level 1 is `1.`, level 2 is `a.`, level 3 is `i.` -- so a flat run of lists
    arrives numbered `1. 2. 3.` however the markup asks to be drawn. The
    document this was found on uses exactly that scheme, because Google Docs
    wrote it.

    Returns (html, plain lines, characters dropped, markers added, notes).
    """
    bodies: list[str] = []
    items: list[Paragraph] = []
    plain: list[str] = []
    dropped = added = ""
    notes: list[str] = []

    index = 0
    while index < len(run):
        item = run[index]
        html, text, item_dropped, item_added = _list_item_html(item, scale, shading)
        if above and (points := above.get(id(item), 0.0)) > 0:
            html = _add_margin(html, "top", points, scale)
        plain.append(text)
        dropped += item_dropped
        added += item_added
        index += 1

        # Everything deeper than this item belongs to it, however much deeper --
        # a document may skip a level, and the items are still its children.
        child_start = index
        while index < len(run) and run[index].level > level:
            index += 1
        if index > child_start:
            child_html, child_plain, child_dropped, child_added, child_notes = (
                _nested_list_html(
                    run[child_start:index],
                    run[child_start].level,
                    scale,
                    shading,
                    above,
                )
            )
            # Inside the `<li>`, so the destination reads it as a sub-list.
            html = html[: -len("</li>")] + child_html + "</li>"
            plain.extend(child_plain)
            dropped += child_dropped
            added += child_added
            notes.extend(child_notes)

        bodies.append(html)
        items.append(item)

    list_style = {"margin": "0 0 0.35em 0", "padding-left": "1.6em"}
    background = (
        shading.behind(_box([l for i in items for l in i.lines])) if shading else None
    )
    if background is not None:
        list_style["background-color"] = f"#{background:06x}"
    markup, note = _list_html(items, bodies, _style_attr(list_style))
    if note:
        notes.append(note)
    return markup, plain, dropped, added, notes


def _picture_html(pic: Picture, left_origin: float, span: float | None) -> str:
    """An image at its own size, aligned as the page places it."""
    import base64

    width = pic.bbox[2] - pic.bbox[0]
    height = pic.bbox[3] - pic.bbox[1]
    img = (
        '<img src="data:image/png;base64,'
        + base64.b64encode(pic.png).decode("ascii")
        + f'" style="width:{width:.0f}pt;height:{height:.0f}pt">'
    )
    wrap = {"margin": "0 0 0.35em 0"}
    if span:
        centre = (pic.bbox[0] + pic.bbox[2]) / 2 - left_origin
        if centre > span * 0.66:
            wrap["text-align"] = "right"
        elif abs(centre - span / 2) < span * 0.08:
            wrap["text-align"] = "center"
    return f"<p{_style_attr(wrap)}>{img}</p>"


def _box_grid_html(
    grid: BoxGrid,
    scale: float,
    shading: "Shading | None",
    left_origin: float,
    span: float | None,
) -> tuple[str, list[str], str, str, list[str]]:
    """A band of drawn boxes as one outer grid of bordered cells.

    The outer table is borderless scaffolding -- it exists because two tables
    cannot sit beside each other at any destination. Each box is a cell that
    draws the border the document draws, and its content is flowed exactly as
    a page is, against the box's own margins -- so stop rows inside a box land
    at the box's stops, not the page's.
    """
    if span is None or span <= 0:
        left_origin = grid.bbox[0]
        span = max(grid.bbox[2] - grid.bbox[0], 1.0)

    occupied: set[tuple[int, int]] = set()
    starts = {(c.row, c.col): c for c in grid.cells}
    for c in grid.cells:
        for r in range(c.row, c.row + c.rowspan):
            for k in range(c.col, c.col + c.colspan):
                occupied.add((r, k))

    dropped_total = ""
    added_total = ""
    notes: list[str] = []
    cell_texts: dict[tuple[int, int], list[str]] = {}
    cell_html: dict[tuple[int, int], str] = {}
    for cell in grid.cells:
        x0, y0, x1, y1 = cell.bbox
        parts, texts, dropped, added, extra = _flow(
            cell.blocks, scale, shading, x0, (x0 + x1) / 2, x1 - x0
        )
        dropped_total += dropped
        added_total += added
        notes.extend(extra)
        cell_texts[(cell.row, cell.col)] = [t for t in texts if t]
        width = sum(
            grid.cols[k + 1] - grid.cols[k]
            for k in range(cell.col, cell.col + cell.colspan)
        )
        style = {
            "width": f"{width / span * 100:.1f}%",
            "border": f"1px solid #{cell.color:06x}",
            "padding": "4px 8px",
            "vertical-align": "top",
        }
        spans = (
            (f' rowspan="{cell.rowspan}"' if cell.rowspan > 1 else "")
            + (f' colspan="{cell.colspan}"' if cell.colspan > 1 else "")
        )
        cell_html[(cell.row, cell.col)] = (
            f"<td{spans}{_style_attr(style)}>" + "".join(parts) + "</td>"
        )

    rows_html = []
    for r in range(len(grid.rows) - 1):
        tds = []
        for k in range(len(grid.cols) - 1):
            if (r, k) in starts:
                tds.append(cell_html[(r, k)])
            elif (r, k) not in occupied:
                width = (grid.cols[k + 1] - grid.cols[k]) / span * 100
                tds.append(
                    f'<td style="width:{width:.1f}%;padding:0;border:none">'
                    "</td>"
                )
        rows_html.append(f"<tr>{''.join(tds)}</tr>")

    table_style = {
        "width": f"{min((grid.bbox[2] - grid.bbox[0]) / span, 1.0) * 100:.1f}%",
        "table-layout": "fixed",
        # The *separate* border model, deliberately: under border-collapse the
        # scaffold's hidden border would win the conflict against the box
        # cells' own solid borders (hidden beats everything -- the same fact
        # `_aligned_rows_html` exploits in the other direction) and erase the
        # rectangles this table exists to draw.
        "border-collapse": "separate",
        "border-spacing": "0",
        "border": "none",
        "margin": "0 0 0.35em 0",
    }
    # Where the band of boxes begins, as the page places it: an answer box
    # drawn at the right of a question came out against the left margin.
    # After the shorthand, which would reset it.
    if grid.bbox[0] - left_origin > 1.0:
        table_style["margin-left"] = f"{(grid.bbox[0] - left_origin) * scale:.1f}pt"
    html = (
        f'<table border="0"{_style_attr(table_style)}>'
        + "".join(rows_html)
        + "</table>"
    )
    # Text reads a column of boxes top to bottom before crossing the corridor,
    # the same order a side-by-side split reads.
    ordered = sorted(grid.cells, key=lambda c: (c.col, c.row))
    texts = [t for c in ordered for t in cell_texts[(c.row, c.col)]]
    return html, texts, dropped_total, added_total, notes


# Below this much extra white nobody sees a gap, in ems of the body size.
SPACE_MIN_EMS = 0.3
# A document may leave a great deal of white, but reproducing all of it inside
# a pasted fragment reads as a fault rather than as the document.
SPACE_MAX_EMS = 4.0


def _block_span(b) -> tuple[int | None, float, float] | None:
    """A block's page and vertical extent, for measuring the white around it.

    The page is None where the block does not carry one -- a drawn rule knows
    only where it is. Unknown is not "page 0": treating it as one made every
    rule a page break, and the gap under a section rule stopped travelling.
    """
    if isinstance(b, Divider):
        return (None, b.y, b.y)
    if isinstance(b, (Table, Picture)):
        return (None, b.bbox[1], b.bbox[3])
    lines = getattr(b, "lines", None)
    if callable(lines):
        lines = lines()
    if not lines:
        return None
    return (
        lines[0].page,
        min(l.bbox[1] for l in lines),
        max(l.bbox[3] for l in lines),
    )


def _extra_space(blocks: list[Block]) -> dict[int, float]:
    """How much white the document leaves above each block, beyond its usual.

    Vertical rhythm is typography, not decoration: a form separates its groups
    with a blank line, and a fixed margin on every block flattens the lot into
    one grey slab -- a Singapore arrival card lost every one of its group and
    section breaks that way, which is the first thing anyone notices.

    Measured against the document's *own* usual gap rather than against a
    constant, so only the deliberate breaks travel: a page set at one spacing
    throughout reports no extra anywhere and is emitted exactly as before.
    """
    spans = [_block_span(b) for b in blocks]
    gaps: dict[int, float] = {}
    for i in range(1, len(blocks)):
        here, above = spans[i], spans[i - 1]
        # Across a page break the distance between two blocks means nothing.
        if here is None or above is None:
            continue
        if None not in (here[0], above[0]) and here[0] != above[0]:
            continue
        if (gap := here[1] - above[2]) >= 0:
            gaps[i] = gap
    if not gaps:
        return {}
    usual = statistics.median(gaps.values())
    sizes = [r.size for b in blocks for r in b.runs if r.size]
    body = statistics.median(sizes) if sizes else 11.0
    floor, ceiling = body * SPACE_MIN_EMS, body * SPACE_MAX_EMS
    return {
        i: min(gap - usual, ceiling)
        for i, gap in gaps.items()
        if gap - usual >= floor
    }


def _body_size(blocks: list[Block]) -> float:
    sizes = [r.size for b in blocks for r in b.runs if r.size]
    return statistics.median(sizes) if sizes else 11.0


def _roomy_items(blocks: list[Block]) -> set[int]:
    """Indices of list items the document spaces as widely as its paragraphs.

    Same measurement as `_extra_space`, read the other way: not the excess over
    the usual gap but whether the gap above an item reaches it at all. A list
    set tight -- every gap well under the usual -- stays tight.
    """
    spans = [_block_span(b) for b in blocks]
    gaps: dict[int, float] = {}
    for i in range(1, len(blocks)):
        here, above = spans[i], spans[i - 1]
        if here is None or above is None:
            continue
        if None not in (here[0], above[0]) and here[0] != above[0]:
            continue
        if (gap := here[1] - above[2]) >= 0:
            gaps[i] = gap
    if not gaps:
        return set()
    usual = statistics.median(gaps.values())
    slack = _body_size(blocks) * 0.1
    return {
        i
        for i, gap in gaps.items()
        if getattr(blocks[i], "kind", "") == "listitem" and gap >= usual - slack
    }


def _add_margin(html: str, side: str, points: float, scale: float) -> str:
    """Add a margin to a block's own markup, on top of what it already sets.

    Appended to the style it already carries rather than prepended, because the
    `margin` shorthand every block writes would otherwise reset that side back
    to zero. Points, and scaled with the type, for the same reason indents are.
    """
    if points <= 0 or not html.startswith("<"):
        return html
    head = re.match(r"<\w+[^>]*>", html)
    if head is None:
        return html
    tag = head.group()
    spaced = f"margin-{side}:{points * scale:.1f}pt"
    if 'style="' in tag:
        tag = re.sub(r'style="([^"]*)"', rf'style="\1;{spaced}"', tag, count=1)
    else:
        tag = f'{tag[:-1]} style="{spaced}">'
    rest = html[head.end():]
    # An item's text is a paragraph inside it (`_list_item_html`), and Word
    # reads the spacing off that paragraph, so it carries the margin too.
    if tag.startswith("<li") and rest.startswith("<p"):
        rest = _add_margin(rest, side, points, scale)
    return tag + rest


def _flow(
    blocks: list[Block],
    scale: float,
    shading: "Shading | None",
    left_origin: float,
    midpoint: float | None,
    span: float | None = None,
    centred: bool = False,
) -> tuple[list[str], list[str], str, str, list[str]]:
    """Render a sequence of blocks. The one place block markup is decided.

    Shared by the document and by every table cell, so a bulleted list inside a
    cell becomes the same list it would be outside one.
    """
    spacing = _extra_space(blocks)
    roomy = _roomy_items(blocks)
    body = _body_size(blocks)
    html_parts: list[str] = []
    text_parts: list[str] = []
    notes: list[str] = []
    dropped_total = ""
    added_total = ""
    # Known only where the column's extent is: inside a cell it is the cell that
    # bounds the text, and a cell's own alignment is not recovered.
    right_edge = left_origin + span if span else None

    # One document, one set of stops. A résumé sets every employer at the same
    # left edge and every date against the same right margin, so those are two
    # stops used six times -- not six pairs of stops. Grouping the rows into a
    # table per run of adjacent ones gave each run a grid of its own, computed
    # from where that run's own pieces happen to start, and the same stop then
    # arrived at a different column boundary in each table. A browser hides it,
    # because right alignment inside a full-width table lands on the margin
    # whatever the column is; Google Docs sizes a pasted table's columns for
    # itself and the dates came out ragged -- "May 2029" further right than the
    # date below it. Measured once, over every stop row the selection holds, so
    # the six tables differ only in their colspans.
    shared_grid = None
    if span:
        every = [
            sorted(b.lines, key=lambda l: l.bbox[0])
            for b in blocks
            if isinstance(b, Paragraph) and b.kind != "listitem" and _stop_row(b)
        ]
        if len(every) > 1:
            shared_grid = _stop_grid(every, left_origin, left_origin + span)
    # Which of those columns the document sets against the right margin, judged
    # over the same rows: a lone employer/date table cannot see that the
    # column its date fills is the one every other date is right-set to.
    shared_right_set = (
        _right_set_columns(every, shared_grid, left_origin, left_origin + span)
        if shared_grid
        else None
    )

    def spaced(markup: str, at: int) -> str:
        """Place the white above a block on whichever paragraph can hold it.

        Never on the block itself when that block is a container. Google Docs
        does not give a pasted table a margin -- it pushes the declared margin
        down onto the paragraph inside every one of its cells, so 15pt above a
        two-row group arrived as 15pt above *each* row and spread the whole
        form out. Same family of behaviour as the block borders it discards and
        the page fills it ignores: box properties on a container do not survive
        the paste, so the space is given to the paragraph before it instead.
        """
        points = spacing.get(at, 0.0)
        if points <= 0:
            return markup
        if markup.startswith("<p"):
            return _add_margin(markup, "top", points, scale)
        if html_parts and html_parts[-1].startswith("<p"):
            html_parts[-1] = _add_margin(html_parts[-1], "bottom", points, scale)
        return markup

    index = 0
    while index < len(blocks):
        b = blocks[index]
        start = index
        if isinstance(b, Divider):
            html_parts.append(spaced(_divider_html(), start))
            index += 1
            continue

        if isinstance(b, Table) and b.method == "rows":
            # A level side-by-side region (`columns.py`): every visual row is
            # one row of one table, its cells at the pieces' own stops, the
            # grid measured over the region alone and the table drawn at the
            # region's width in points -- the tab-stop form, sized like a
            # layout table. Inside a cell the pieces would be joined by a tab
            # a destination shows as one space ("40 marks 30%").
            rows_ = [
                Paragraph(lines=sorted((l for cell in row for l in cell), key=lambda l: l.bbox[0]))
                for row in b.cells
                if any(row)
            ]
            room = max(DEST_BODY_PT - max(b.bbox[0] - left_origin, 0.0) * scale, 1.0)
            html_parts.append(
                spaced(
                    _aligned_rows_html(
                        rows_, scale, shading, b.bbox[0], b.bbox[2] - b.bbox[0],
                        width_pt=min((b.bbox[2] - b.bbox[0]) * scale, room),
                        indent_pt=max(b.bbox[0] - left_origin, 0.0) * scale,
                    ),
                    start,
                )
            )
            text_parts.extend(p.text.strip() for p in rows_)
            index += 1
            continue

        if isinstance(b, Table):
            html, text, dropped, added = _table_html(
                b, scale, shading, span,
                # A layout table opens where its columns open. A drawn table
                # keeps its width claim only; its indent was never measured.
                left_origin if b.method == "columns" else None,
            )
            html_parts.append(spaced(html, start))
            text_parts.append(text)
            dropped_total += dropped
            added_total += added
            index += 1
            continue

        if isinstance(b, BoxGrid):
            html, texts, dropped, added, extra = _box_grid_html(
                b, scale, shading, left_origin, span
            )
            html_parts.append(spaced(html, start))
            text_parts.extend(texts)
            dropped_total += dropped
            added_total += added
            notes.extend(extra)
            index += 1
            continue

        if isinstance(b, Picture):
            html_parts.append(spaced(_picture_html(b, left_origin, span), start))
            index += 1
            continue

        # Consecutive list items become one real list, which is what supplies the
        # marker, the gap after it, and the hanging indent on wrapped lines. A
        # run ends where the kind of enumeration changes, so a numbered list
        # following bullets does not inherit their markup.
        if b.kind == "listitem" and not _stray_ordinal(
            blocks, index, midpoint is None
        ):
            run_start = index
            base_level = b.level
            # A run ends where the list does, not where the enumeration changes.
            # It used to break on a change of marker kind, which is precisely
            # what a change of *depth* looks like -- so an outline of
            # "5." over "a." over "i." came out as three lists side by side
            # instead of three inside each other, and every destination that
            # styles a list by its level then numbered all three alike.
            while (
                index < len(blocks)
                and getattr(blocks[index], "kind", "") == "listitem"
                and (
                    blocks[index].level > base_level
                    or marker_kind(blocks[index].marker) == marker_kind(b.marker)
                )
                and blocks[index].level >= base_level
            ):
                index += 1
            run = blocks[run_start:index]

            # The white the document leaves above an item, beyond its usual
            # (`_extra_space`), goes on that item. `spaced` places only the
            # run's own leading gap; between items there was nothing to place
            # it on, and a handout setting 8pt between its bullets arrived as
            # a solid block.
            above = {
                id(blocks[i]): spacing[i]
                for i in range(run_start + 1, index)
                if i in spacing
            }
            # And an item the document sets as far from its neighbour as it
            # sets its paragraphs is spaced like a paragraph. Items carry
            # 0.15em to a paragraph's 0.35em because most lists are set
            # tight; the bomb-lab handout's are not (9.4pt between bullets,
            # 9.4pt between paragraphs) and arrived cramped against the
            # prose around them.
            for i in roomy:
                if run_start < i < index:
                    above[id(blocks[i])] = above.get(id(blocks[i]), 0.0) + 0.2 * body
            markup, plain, dropped, added, run_notes = _nested_list_html(
                run, base_level, scale, shading, above
            )
            # The item that owns this run can be outside the selection -- drag
            # from "Duties and responsibilities of the Treasurer" and the `5.`
            # in front of it is not captured, though the page knows it is there.
            # Its depth still has to reach the destination, because a
            # destination that styles a list by level has no other way to know,
            # so the missing levels are rebuilt as empty scaffolding. The
            # markers are suppressed: nothing was selected at those levels and
            # nothing may be invented (SR-1). Carries no characters, so like
            # dividers and backdrops it costs the integrity check nothing.
            # `<ul>`, never `<ol>`: Word draws a marker for the empty item
            # whatever the style says, and a "1." above a run of dashes
            # (the bomb-lab handout's tips under "gdb") is an invented
            # number where a stray bullet is merely a stray bullet. Both
            # spellings of "none", for the same reason `list-style-type` is
            # written beside `type=` -- which one an importer reads is not
            # knowable from here.
            # A bare `<ul>` around the list, with no `<li>` of its own: Word
            # makes an empty bulleted line of a wrapper item however its style
            # reads (measured 2026-08-16: `<ol>` drew "1.", `<ul>` a bullet,
            # `display:none` an item indented to infinity), and reads a list
            # nested straight inside a list at the deeper level, which is all
            # the wrapper is for. Both spellings of "none" for the importers
            # that would draw a marker for the outer list itself.
            for _ in range(base_level):
                markup = (
                    '<ul style="margin:0;padding-left:1.6em;'
                    f'list-style:none;list-style-type:none">{markup}</ul>'
                )
            text_parts.extend(plain)
            dropped_total += dropped
            added_total += added
            notes.extend(run_notes)
            html_parts.append(spaced(markup, start))
            continue

        # A run of them, for the same reason list items are collected into one
        # list: what the destination does to two adjacent tables is not what it
        # does to two rows of one. Only at the top level: inside a table cell
        # (midpoint None) a nested table is worse than the tabs.
        # A run opens on a row the author plainly set to stops, and may then
        # take in rows that merely land on the columns those rows stated. Never
        # the other way round: `_fits_grid` alone would let a column measured
        # somewhere else in the selection start a table here.
        if midpoint is not None and _stop_row(b):
            pairs = []
            while (
                index < len(blocks)
                and isinstance(blocks[index], Paragraph)
                and blocks[index].kind != "listitem"
                and (
                    _stop_row(blocks[index])
                    or _fits_grid(blocks[index], shared_grid)
                )
            ):
                pairs.append(blocks[index])
                text_parts.append(blocks[index].text.strip())
                index += 1
            html_parts.append(
                spaced(
                    _aligned_rows_html(
                        pairs,
                        scale,
                        shading,
                        left_origin,
                        span,
                        shared_grid,
                        shared_right_set,
                    ),
                    start,
                )
            )
            continue

        html_parts.append(
            spaced(
                _paragraph_html(
                    b, left_origin, scale, shading, right_edge, centred
                ),
                start,
            )
        )
        text_parts.append(b.text.strip())
        index += 1

    return html_parts, text_parts, dropped_total, added_total, notes


def _document(
    blocks: list[Block], scale: float, shading: "Shading | None" = None
) -> tuple[str, str, str, str, list[str]]:
    all_lines = [
        l
        for b in blocks
        for l in (
            b.lines
            if isinstance(b, (Paragraph, BoxGrid))
            else b.all_lines
            if isinstance(b, Table)
            else []
        )
    ]
    left_origin = min((l.bbox[0] for l in all_lines), default=0.0)
    right_edge = max((l.bbox[2] for l in all_lines), default=0.0)
    midpoint = left_origin + (right_edge - left_origin) * 0.5

    html_parts, text_parts, dropped, added, notes = _flow(
        blocks, scale, shading, left_origin, midpoint, right_edge - left_origin
    )
    wrapper = {"white-space": "normal"}
    page = shading.page if shading else None
    if page is not None:
        wrapper["background-color"] = f"#{page:06x}"
        wrapper["padding"] = "8px"
    doc = (
        '<meta charset="utf-8">'
        f"<div{_style_attr(wrapper)}>" + "".join(html_parts) + "</div>"
    )
    return doc, "\n\n".join(t for t in text_parts if t), dropped, added, notes


def render(
    blocks: list[Block],
    warnings: list[str] | None = None,
    shading: "Shading | None" = None,
) -> Rendered:
    """Render blocks to HTML and plain text."""
    if not blocks:
        return Rendered(html="", text="", warnings=list(warnings or []))

    doc, text, dropped, added, notes = _document(blocks, 1.0, shading)
    rtf_doc, _, _, _, _ = _document(blocks, RTF_SIZE_SCALE, shading)
    return Rendered(
        html=doc,
        text=text,
        rtf_html=rtf_doc,
        dropped_markers=dropped,
        added_markers=added,
        warnings=list(warnings or []) + notes,
    )


# ---------------------------------------------------------------------------
# The spreadsheet form
#
# A grid destination wants cells, and everything that makes a document readable
# is noise in one: a rule between sections is not a row, a bullet is not data,
# and a blank line between rows leaves every other row of the sheet empty. So
# the same blocks are laid out again as rows of fields rather than reworded --
# no character is added, removed or reordered, which is why the same integrity
# check covers both forms unchanged.
# ---------------------------------------------------------------------------


def _grid_rows(blocks: list[Block]) -> list[list[str]]:
    """Every block as a row of fields.

    A table contributes its own rows. Any other block contributes one row, split
    on the tabs `line_separator` already put between pieces set to a tab stop --
    "Customer Number :<tab>423667<tab>USD" is three fields, and it was three
    fields on the page too.
    """
    from .structure import join_lines

    rows: list[list[str]] = []
    for b in blocks:
        if isinstance(b, (Divider, Picture)):
            # Carries no characters, and a sheet has no place to draw it.
            continue
        if isinstance(b, Table):
            for row in b.cells:
                rows.append([join_lines(cell).strip() for cell in row])
            continue
        if isinstance(b, BoxGrid):
            # Each box in turn, down a column of boxes before crossing over --
            # the sheet form has no side-by-side, so the boxes stack.
            for cell in sorted(b.cells, key=lambda c: (c.col, c.row)):
                rows.extend(_grid_rows(cell.blocks))
            continue
        text = b.text.strip()
        if not text:
            continue
        rows.append([field.strip() for field in text.split("\t")])
    return rows


def render_grid(blocks: list[Block], warnings: list[str] | None = None) -> Rendered:
    """Render blocks for a spreadsheet.

    Both representations are built from one list of rows, so the HTML a sheet
    reads and the tab-separated text it falls back to cannot disagree about how
    many cells there are.

    List markers are left exactly as the document wrote them. The document form
    removes a bullet so `<li>` can draw its own and accounts for it in
    `dropped_markers`; here there is no list markup to draw one, so nothing is
    removed and nothing has to be accounted for.
    """
    if not blocks:
        return Rendered(html="", text="", warnings=list(warnings or []))

    rows = _grid_rows(blocks)
    if not rows:
        return Rendered(html="", text="", warnings=list(warnings or []))

    body = "".join(
        "<tr>"
        + "".join(f"<td>{html_mod.escape(field)}</td>" for field in row)
        + "</tr>"
        for row in rows
    )
    doc = (
        '<meta charset="utf-8">'
        '<table border="0" style="border-collapse:collapse">' + body + "</table>"
    )
    return Rendered(
        html=doc,
        text="\n".join("\t".join(row) for row in rows),
        rtf_html=doc,
        warnings=list(warnings or []),
    )


# ---------------------------------------------------------------------------
# The message form
#
# A chat window is not a poor word processor; it is a different medium. It has
# no typeface, no colour, no indent and no table, and the two representations a
# rich destination reaches for are worse than useless here -- WhatsApp reads
# plain text and interprets a handful of characters *in* that text as
# formatting instructions. So this form composes the formatting itself, out of
# characters, and ships nothing else. Offering an HTML form beside it would
# invite the destination to use that instead and discard everything below.
#
# What each thing costs:
#
#   bold, italic, strikethrough   native, via `*x*` `_x_` `~x~`
#   underline                     does not exist in WhatsApp. Dropped.
#   typeface, size, colour        do not exist. Dropped, and rightly.
#   a table                       no native form, but a workaround: WhatsApp
#                                 renders text between triple backticks in a
#                                 face where every character is the same width,
#                                 so padding with spaces lines columns up
#                                 exactly. This is the whole trick, and it is
#                                 also why the same output is wrong for
#                                 iMessage, which has no such face.
#
# Every character this form adds -- a pipe, a backtick, an emphasis marker, a
# repeated label -- is enumerated in `added_markers`, which is what lets the
# content check still hold over a form that writes characters the document
# never contained.
# ---------------------------------------------------------------------------

# How wide a padded table may be before it is reshaped instead. UNMEASURED: it
# is the width at which WhatsApp's own bubble wraps a same-width-character
# block on a Mac, which cannot be read from here -- one message settles it, and
# until someone sends one this is a guess (see the notes' rule about constants
# standing in for measurements). Too small only costs a table its shape; too
# large lets one wrap, which destroys the alignment the block exists for.
MESSAGE_MAX_WIDTH = SETTINGS.message_width

# The characters WhatsApp reads as instructions. It has no escape, so one of
# these already in the document will be eaten whatever we do; all that can be
# done is say so (SR-2).
MESSAGE_SPECIAL = "*_~`"

_NUMERIC = re.compile(r"^[-+(]?[\d][\d.,:/%+-]*\)?[%]?$")


def _display_width(text: str) -> int:
    """How many character cells `text` occupies in a same-width face.

    Not `len`: a CJK character occupies two cells, and padding computed from the
    character count leaves a column visibly out of step for the rest of the
    table.
    """
    import unicodedata

    return sum(
        2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text
    )


def _pad(text: str, width: int, right: bool = False) -> str:
    gap = " " * max(0, width - _display_width(text))
    return (gap + text) if right else (text + gap)


# No column is squeezed below this. Narrower than about this and a column of
# ordinary words breaks mid-word on every line, which is worse than not being a
# table at all.
MIN_COLUMN = 8


def _fit_widths(natural: list[int], available: int) -> list[int] | None:
    """Column widths that fit `available` cells, or None if they cannot.

    The first version of this simply refused a table wider than the budget,
    which is why a course schedule with one long lesson column arrived as a list
    of labelled stacks instead of a table -- the columns were fine, one of them
    was merely verbose. Text wraps; that is what makes a column narrow rather
    than impossible. So the widest column gives up a cell at a time until the
    row fits, and only a table that cannot fit even at `MIN_COLUMN` each gives
    up being a table.
    """
    widths = list(natural)
    if sum(widths) <= available:
        return widths
    if len(widths) * MIN_COLUMN > available:
        return None
    while sum(widths) > available:
        widest = max(range(len(widths)), key=lambda i: widths[i])
        if widths[widest] <= MIN_COLUMN:
            return None
        widths[widest] -= 1
    return widths


def _wrap(text: str, width: int) -> list[str]:
    """`text` broken onto lines of at most `width` cells, on word boundaries."""
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}" if current else word
        if not current or _display_width(trial) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)

    # A single word longer than its column has nowhere to break, so it is cut.
    # Rare, and better than one line running past the edge and taking the whole
    # table's alignment with it.
    out: list[str] = []
    for line in lines:
        while _display_width(line) > width:
            out.append(line[:width])
            line = line[width:]
        out.append(line)
    return out


def _emphasised(para: Paragraph) -> tuple[str, str]:
    """A paragraph's text with WhatsApp's own emphasis markers, and what they cost.

    The markers must touch the text they mark -- `* bold *` is three literal
    characters and no emphasis -- so a run's leading and trailing spaces are
    left outside them.
    """
    pieces: list[tuple[str, bool, bool]] = []
    for index, line in enumerate(para.lines):
        if index:
            gap = line_separator(para.lines[index - 1], line)
            if gap == "\t":
                # A tab is a position, and a chat window has none to offer -- it
                # would advance to whatever the client happens to do with one.
                # A space is the honest reading of "these are set apart", and
                # being whitespace it costs the content check nothing.
                gap = " "
            if gap:
                pieces.append((gap, False, False))
        for run in line.runs:
            pieces.append((run.text, run.bold, run.italic))

    # Adjacent pieces of the same emphasis are one span: marking each run
    # separately would put a marker between two halves of one bold phrase.
    merged: list[tuple[str, bool, bool]] = []
    for text, bold, italic in pieces:
        if merged and merged[-1][1] == bold and merged[-1][2] == italic:
            merged[-1] = (merged[-1][0] + text, bold, italic)
        else:
            merged.append((text, bold, italic))

    out, added = [], []
    for text, bold, italic in merged:
        core = text.strip()
        # A list marker is routinely set in the same weight as its item, and
        # "*•*" is both ugly and, sitting at the start of a line, something
        # WhatsApp may try to read as an instruction. Emphasis needs something
        # to emphasise: a span of punctuation is not it.
        if not core or not (bold or italic) or not any(c.isalnum() for c in core):
            out.append(text)
            continue
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        marks = ("*" if bold else "") + ("_" if italic else "")
        out.append(lead + marks + core + marks[::-1] + trail)
        added.append(marks * 2)
    return "".join(out), "".join(added)


def _message_rows(table: Table) -> list[list[str]]:
    """A table's cells, one list per row, each cell keeping the page's own lines.

    Deliberately *not* reflowed, which is the opposite of what the document form
    does, and for a reason. A document destination has a width of its own, so a
    line break that exists only because of the source page width has to go
    (FR-13). A fixed-width block has no width of its own -- it is a picture of
    the page -- so the page's line breaks are the truth in it.

    That matters here more than it sounds. The STAT 310 schedule draws one
    horizontal rule per *week* and puts two days inside each cell, so a cell
    holds "M (Jan 12)" and "W (Jan 14)" as two lines. Flattened to one string
    and wrapped to the column, it broke as "M (Jan 12) W" / "(Jan 14)" -- a
    split the page never made, in a table whose whole point is that the columns
    line up with the source.
    """
    rows = []
    for row in table.cells:
        cells = []
        for cell in row:
            lines = [" ".join(line.text.split()) for line in cell]
            cells.append("\n".join(line for line in lines if line))
        rows.append(cells)
    return rows


def _flat(cell: str) -> str:
    """A cell on one line, for the decisions that are about its content."""
    return " ".join(cell.split())


def _padded_table(
    rows: list[list[str]], labelled: bool, drawn: bool = False
) -> tuple[str, str] | None:
    """Rows as an aligned block, or None if it would be too wide to hold.

    `drawn` says whether the document draws the lattice. It decides everything
    about the separators, and it is not a style choice: a pipe between two
    columns is a rule, and putting one where the page draws none invents
    structure the document does not have. The letter-grade scale on the STAT 310
    syllabus is columns of text held apart by white space and nothing else --
    given pipes and a ruled-off header it read as a bordered table the page had
    never drawn. A drawn table gets both, because it draws both.

    Returns the block and the characters it added. The block is fenced by the
    caller, since the decision to fence at all belongs with the decision to use
    this form rather than the other one.
    """
    # Three cells of separator when there is a rule to draw, two of plain white
    # when there is not -- enough to read as a gap, nothing that reads as ink.
    gap = " | " if drawn else "  "
    columns = max((len(r) for r in rows), default=0)
    if columns < 2:
        return None
    grid = [list(r) + [""] * (columns - len(r)) for r in rows]
    natural = [
        max(
            max((_display_width(seg) for seg in row[c].split("\n")), default=0)
            for row in grid
        )
        for c in range(columns)
    ]
    widths = _fit_widths(natural, MESSAGE_MAX_WIDTH - len(gap) * (columns - 1))
    if widths is None:
        return None

    body = [_numeric(grid, c, 1 if labelled else 0) for c in range(columns)]
    lines, added = [], []
    for index, row in enumerate(grid):
        # A cell too long for its column runs on underneath itself, the way the
        # page ran it on to a second line inside the same drawn cell.
        wrapped = [
            [
                piece
                for segment in row[c].split("\n")
                for piece in _wrap(segment, widths[c])
            ]
            for c in range(columns)
        ]
        for offset in range(max(len(w) for w in wrapped)):
            lines.append(
                gap.join(
                    _pad(
                        wrapped[c][offset] if offset < len(wrapped[c]) else "",
                        widths[c],
                        body[c] and offset == 0,
                    )
                    for c in range(columns)
                ).rstrip()
            )
            added.append(("|" if drawn else "") * (columns - 1))
        # A drawn table draws a rule between every row -- that is how its rows
        # were found in the first place -- and once a row can occupy several
        # lines there is nothing else to say where one ends. Reported on the
        # STAT 310 course schedule, which draws one per week and arrived with
        # none of them.
        last = index == len(grid) - 1
        if drawn and not last and not (labelled and index == 0):
            rule = "-+-".join("-" * widths[c] for c in range(columns))
            lines.append(rule)
            added.append(rule)
        if drawn and labelled and index == 0:
            # A ruled-off header is the one piece of a drawn table that survives
            # into characters, and it is what makes the block read as a table
            # rather than as lines that happen to line up.
            #
            # The line itself is what gets declared, not a description of it: a
            # count of "-" written out by hand missed the "+" at each junction
            # and the content check caught it, which is the check working.
            rule = "-+-".join("-" * widths[c] for c in range(columns))
            lines.append(rule)
            added.append(rule)
    return "\n".join(lines), "".join(added)


# A label is a word or two. Past this it is a sentence, and a row of sentences
# is content that happens to be first.
LABEL_MAX_CHARS = 24


def _looks_like_labels(rows: list[list[str]], header_rows: int) -> bool:
    """Whether a table's first row can be believed to be column headings.

    `header_rows` cannot answer this on its own: `find_ruled_tables` sets it to
    1 for *every* drawn table of more than one row, which is a default rather
    than something the document states. Believed literally it relabelled a
    landscape timetable with its own first row of content -- "Paper 1 Paper 2
    Listening ...: Paper 1 Paper 2 (Listening) ..." -- which says nothing and
    repeats a paragraph on every entry.

    So the row has to look the part as well: two or more headings, each short
    enough to be one. The transcripts' "S.No / Subject Name / Grade" passes; the
    timetable's sixty-character cells do not.
    """
    if not header_rows or not rows:
        return False
    filled = [_flat(c) for c in rows[0] if c.strip()]
    return len(filled) >= 2 and all(len(c) <= LABEL_MAX_CHARS for c in filled)


def _numeric(grid: list[list[str]], column: int, header_rows: int) -> bool:
    """Whether a column holds figures, and so should sit against its right edge.

    Judged on the body only: a header is a word above a column of numbers, and
    counting it would make every numeric column ragged.
    """
    seen = False
    for row in grid[header_rows:]:
        cell = _flat(row[column])
        if not cell:
            continue
        if not _NUMERIC.match(cell):
            return False
        seen = True
    return seen


def _stacked_table(rows: list[list[str]], labelled: bool) -> tuple[str, str]:
    """A table too wide to align, reshaped as one small stack per row.

    Squeezing six columns into a width that holds four produces a wrapped mess
    that is worse than plain sentences, so beyond that width the shape is given
    up rather than the readability -- the same choice `render_grid` makes when a
    document's shape does not suit its destination.

    The header, where there is one, is repeated as the label of every row. That
    *duplicates* characters the selection holds once, which the content check
    would otherwise reject, so every repeat is enumerated in what this returns.
    The check then still catches a drop or an invention here; what it can no
    longer catch is a duplication, because this form declares one.
    """
    labels = rows[0] if labelled else []
    body = rows[1:] if labelled else rows
    out, added = [], []
    if labels:
        # The header stands once at the top before it starts being repeated as
        # a label. Without this it appears only beside the body cells that
        # happen to be filled -- and on a wide table most are not, so a header
        # can vanish entirely. The content check caught exactly that: 207
        # characters dropped from a timetable whose cells are mostly empty.
        heading = [_flat(c) for c in labels if c.strip()]
        if heading:
            out.append(" | ".join(heading))
            added.append("|" * (len(heading) - 1))
    for row in body:
        entry = []
        for index, raw in enumerate(row):
            cell = _flat(raw)
            if not cell:
                continue
            label = _flat(labels[index]) if index < len(labels) else ""
            if label:
                entry.append(f"{label}: {cell}")
                added.append(label + ":")
            else:
                entry.append(cell)
        if entry:
            out.append("\n".join(entry))
    return "\n\n".join(out), "".join(added)


# Two spaces per step. One is invisible against a proportional face; four eats
# a quarter of a phone's width on a document nested three deep.
INDENT_SPACES = 2
# Two left edges closer than this are the same step, not two.
INDENT_TOL = 6.0


def _text_edge(block) -> float | None:
    """Where a block's *text* begins, which is not always where the block does.

    A list marker hangs to the left of the text it introduces, so an item
    carrying a literal "•" begins 8.5pt left of a sibling whose bullet was drawn
    as art and is not in the text at all. Measured from the block those two are
    different indents; measured from the text they are the one indent a reader
    sees. Same distinction `_continues_at` makes about a wrapped line, and for
    the same reason.

    The marker's width is estimated from its line's average advance rather than
    read per character -- `rawdict` costs 200ms to answer that exactly, and the
    result is being clustered to the nearest step anyway.
    """
    if not getattr(block, "lines", None):
        return None
    line = block.lines[0]
    left = line.bbox[0]
    if getattr(block, "kind", "") != "listitem":
        return left
    length = marker_length(block.text)
    if not length or not line.text:
        return left
    advance = (line.bbox[2] - left) / max(1, len(line.text))
    return left + advance * length


def _indent_steps(blocks: list[Block]) -> list[float]:
    """The distinct left edges the selection uses, shallowest first.

    A message window has no ruler, so an indent in points cannot be reproduced
    as an indent in points. What a reader actually sees is *which step* a block
    sits on, and a document uses very few: a margin, a level, a sub-level. So
    the edges are clustered and the step index is what travels.
    """
    edges = sorted(
        edge
        for b in blocks
        if isinstance(b, Paragraph) and (edge := _text_edge(b)) is not None
    )
    steps: list[float] = []
    for edge in edges:
        if not steps or edge - steps[-1] > INDENT_TOL:
            steps.append(edge)
    return steps


def _indented(text: str, steps: list[float], block) -> str:
    """`text` moved right by the step its block sits on."""
    left = _text_edge(block)
    if len(steps) < 2 or left is None:
        return text
    depth = sum(1 for step in steps if left - step > INDENT_TOL)
    if depth <= 0:
        return text
    pad = " " * (INDENT_SPACES * depth)
    return "\n".join(pad + line for line in text.split("\n"))


def _gap(spacing: dict[int, float], at: int, top: bool) -> str:
    """Whether the page leaves extra white above this block."""
    return "loose" if (top and spacing.get(at, 0.0) > 0) else "tight"


def render_message(blocks: list[Block], warnings: list[str] | None = None) -> Rendered:
    """Render blocks for a chat window.

    Plain text only, on purpose: see the note above this section.
    """
    if not blocks:
        return Rendered(html="", text="", warnings=list(warnings or []))

    parts: list[tuple[str, str]] = []  # (text, the kind of block it came from)
    added: list[str] = []
    notes: list[str] = []

    # The same extents the document form measures against, for the same reason:
    # one selection, one set of stops. A grid computed per run of rows puts the
    # same stop in a different place in each run.
    all_lines = [
        l
        for b in blocks
        for l in (
            b.lines
            if isinstance(b, (Paragraph, BoxGrid))
            else b.all_lines
            if isinstance(b, Table)
            else []
        )
    ]
    left_origin = min((l.bbox[0] for l in all_lines), default=0.0)
    right_edge = max((l.bbox[2] for l in all_lines), default=0.0)
    every = [
        sorted(b.lines, key=lambda l: l.bbox[0])
        for b in blocks
        if isinstance(b, Paragraph) and b.kind != "listitem" and _stop_row(b)
    ]
    shared_grid = (
        _stop_grid(every, left_origin, right_edge) if len(every) > 1 else None
    )

    # The page's own indents, as steps. A message has no ruler, so a position in
    # points means nothing here -- but a document uses a handful of distinct
    # left edges, and which step a block sits on is exactly what a reader sees.
    # Reported 2026-08-13: the constitution's III.B.1.a clauses arrived flush
    # against their own parent, so eleven sub-clauses and the heading over them
    # all read as one flat list.
    steps = _indent_steps(blocks)

    # Where the page leaves extra white, so does this. Same measurement the
    # document form makes, and for the same reason: a blank line between every
    # block is not what the page draws -- the constitution sets its clauses on
    # consecutive lines -- and emitting one everywhere doubles the document's
    # own spacing on every paste.
    spacing = _extra_space(blocks)

    def walk(items: list[Block], top: bool = False) -> None:
        index = 0
        while index < len(items):
            b = items[index]
            at = index
            index += 1
            if isinstance(b, (Divider, Picture)):
                # Neither carries a character, and a chat window can hold
                # neither. Drawing a rule out of hyphens would be inventing one.
                continue
            if isinstance(b, BoxGrid):
                for cell in sorted(b.cells, key=lambda c: (c.row, c.col)):
                    walk(cell.blocks)
                continue
            if isinstance(b, Table):
                rows = _message_rows(b)
                if not any(any(c.strip() for c in row) for row in rows):
                    continue
                labelled = _looks_like_labels(rows, b.header_rows)
                aligned = _padded_table(
                    rows, labelled, b.method in ("ruled", "banded")
                )
                if aligned is not None:
                    body, cost = aligned
                    parts.append((f"```\n{body}\n```", "loose"))
                    added.append(cost + "`" * 6)
                else:
                    body, cost = _stacked_table(rows, labelled)
                    parts.append((body, "loose"))
                    added.append(cost)
                    notes.append(
                        "a table was too wide to hold its columns in a chat "
                        "window and was rewritten as one entry per row"
                    )
                continue
            # Pieces the author set to tab stops are a table with no borders,
            # and the document form has always rebuilt them as one. The message
            # form was throwing that away and emitting each row as its own
            # paragraph -- so the syllabus's grade weights and its letter-grade
            # scale, five columns of it, arrived as unrelated lines with a blank
            # line between each. Same run rule as `_flow`: a row plainly set to
            # stops opens it, and rows that merely land on the columns those
            # rows stated may join.
            if _stop_row(b):
                run = [b]
                while index < len(items):
                    nxt = items[index]
                    if not (
                        isinstance(nxt, Paragraph)
                        and nxt.kind != "listitem"
                        and (_stop_row(nxt) or _fits_grid(nxt, shared_grid))
                    ):
                        break
                    run.append(nxt)
                    index += 1
                grid = shared_grid or _stop_grid(
                    [sorted(r.lines, key=lambda l: l.bbox[0]) for r in run],
                    left_origin,
                    right_edge,
                )
                rows = [
                    [
                        # A stop row *is* one visual line -- that is what
                        # `_stop_row` tests -- so two pieces in one cell sit
                        # beside each other, not under. The letter-grade scale
                        # sets "A" and "[93, 98)" in different typefaces, which
                        # makes them two pieces, and stacking them put the
                        # bracket on a row of its own.
                        " ".join(
                            " ".join(line.text.split())
                            for line in cell
                            if line.text.strip()
                        )
                        for cell in _row_groups(
                            sorted(r.lines, key=lambda l: l.bbox[0]), grid
                        )
                    ]
                    for r in run
                ]
                aligned = _padded_table(rows, False)
                if aligned is not None:
                    body, cost = aligned
                    parts.append((f"```\n{body}\n```", "loose"))
                    added.append(cost + "`" * 6)
                    continue
                # Too wide to align: fall through and emit them as they were.
                for r in run:
                    text, cost = _emphasised(r)
                    if text.strip():
                        parts.append((_indented(text, steps, r), "tight"))
                        added.append(cost)
                continue

            if isinstance(b, Paragraph):
                text, cost = _emphasised(b)
                if not text.strip():
                    continue
                if b.kind == "listitem" and b.drawn_marker:
                    # The bullet exists only as drawn art, so there is nothing
                    # in the text to carry it and no list markup here to draw
                    # one. The plain form of the document profile invents the
                    # same "•" for the same reason and declares it; a partial
                    # drag over a résumé loses the second item's bullet
                    # otherwise, because whether a marker was reported is an
                    # accident of how the producer stored it.
                    text = "• " + text.lstrip()
                    cost += "•"
                parts.append((_indented(text, steps, b), _gap(spacing, at, top)))
                added.append(cost)

    walk(blocks, top=True)
    if not parts:
        return Rendered(html="", text="", warnings=list(warnings or []))

    # Consecutive items of one list sit line under line; everything else gets a
    # blank line, the way a person typing the message would.
    text = parts[0][0]
    for (previous, _), (current, kind) in zip(parts, parts[1:]):
        text += ("\n\n" if kind == "loose" else "\n") + current
    # A page's own line endings leave trailing spaces all over a paste, and a
    # chat window shows them as a ragged right edge on every line.
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()

    if any(c in text for c in MESSAGE_SPECIAL):
        # Only worth saying when the document itself brought one: our own
        # markers are always balanced and always intended.
        document_specials = sum(
            1 for c in "".join(p for p, _ in parts) if c in MESSAGE_SPECIAL
        ) - sum(1 for c in "".join(added) if c in MESSAGE_SPECIAL)
        if document_specials > 0:
            notes.append(
                f"{document_specials} character(s) of this selection are ones "
                "WhatsApp reads as formatting instructions (* _ ~ `); it has no "
                "way to be told otherwise, so they may not appear as written"
            )

    return Rendered(
        html="",
        text=text,
        added_markers="".join(added),
        warnings=list(warnings or []) + notes,
    )


# ---------------------------------------------------------------------------
# Content integrity (SR-1)
# ---------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")


def html_text(doc: str) -> str:
    """The visible text of a fragment we generated, for verification."""
    stripped = _TAG.sub("\n", doc)
    return html_mod.unescape(stripped)


def verify(rendered: Rendered, captured: str) -> tuple[bool, str]:
    """Check that the rendered output says exactly what was captured.

    Compared as a character multiset in folded form. Multiset rather than
    sequence, because recovering reading order legitimately moves text relative
    to how the file stored it (FR-14) -- a heading routinely follows its own body
    in the content stream. Folded, because reflow and markup introduce whitespace
    that carries no content.

    What survives is the guarantee that matters: no character may be dropped,
    duplicated or invented. Reordering is confined to whole runs, which are never
    rewritten, so a plausible-looking alteration cannot slip through (SR-1).
    """
    from collections import Counter

    want = Counter(fold(captured))
    got = Counter(fold(html_text(rendered.html))) + Counter(fold(rendered.dropped_markers))
    if want == got:
        return True, ""

    missing = want - got
    extra = got - want

    def describe(counter) -> str:
        items = sorted(counter.items(), key=lambda kv: -kv[1])[:8]
        return ", ".join(f"{c!r}x{n}" for c, n in items)

    parts = []
    if missing:
        parts.append(f"dropped {sum(missing.values())} char(s): {describe(missing)}")
    if extra:
        parts.append(f"introduced {sum(extra.values())} char(s): {describe(extra)}")
    return False, "; ".join(parts)


def unrenderable(text: str) -> int:
    """How many characters no destination can be expected to draw.

    Symbol and Wingdings encode their glyphs in the private use area, where a
    codepoint means whatever the font that was left behind in the PDF says it
    means and nothing anywhere else. A lone one introducing a line is a bullet
    and is recognised as such, but one used as content -- a set-membership sign
    in a maths paper, a tick in a form -- is a real character of the document
    that no substitute can be invented for without changing what it says (SR-1).

    So it travels unchanged and is counted, because a paste that will show empty
    boxes is a loss of fidelity the user is entitled to know about (SR-2, G5).
    """
    return sum(1 for c in text if 0xE000 <= ord(c) <= 0xF8FF)


def verify_text(rendered: Rendered, captured: str) -> tuple[bool, str]:
    """Check the plain representation says exactly what was captured, too.

    The rich form is not the only one that ships. A chat client is handed the
    plain string and nothing else (C6), so checking only the HTML leaves the
    representation most destinations actually use unguarded -- and SR-1 is a
    property of every output, not of the best one.

    The markers the plain form has to spell out itself are enumerated in
    `added_markers`, the mirror of `dropped_markers`, so the exception stays
    counted rather than tolerated.
    """
    from collections import Counter

    want = Counter(fold(captured)) + Counter(fold(rendered.added_markers))
    got = Counter(fold(rendered.text)) + Counter(fold(rendered.dropped_markers))
    if want == got:
        return True, ""
    missing, extra = want - got, got - want
    parts = []
    if missing:
        parts.append(f"plain text drops {sum(missing.values())} char(s)")
    if extra:
        parts.append(f"plain text introduces {sum(extra.values())} char(s)")
    return False, "; ".join(parts)


def verify_runs(blocks: list[Block], captured: list[Run]) -> tuple[bool, str]:
    """Check every emitted run is one of the runs that was captured.

    A structural companion to `verify`: it establishes traceability (A7) by
    identity rather than by comparing text, so text that happens to coincide
    cannot stand in for text that was actually selected.
    """
    allowed = {id(r) for r in captured}
    for b in blocks:
        for r in b.runs:
            if id(r) not in allowed:
                return False, f"untraceable run {r.text[:40]!r} on page {r.page}"
    return True, ""
