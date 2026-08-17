"""Google Docs' own clipboard form, built from the HTML we already emit.

Docs is not HTML: it paints a private document model onto a canvas, and a
pasted HTML fragment is *translated* into that model by an importer that keeps
only what the model has a slot for. Fixed positions, tab stops, column widths
in points and the spacing between rows all fall through (see the Docs rows in
CLAUDE.md's facts table -- every one of them is this importer at work).

When Docs itself copies, it puts its own model on the clipboard beside the
HTML, as a JSON payload under
`application/x-vnd.google-docs-document-slice-clip+wrapped`, wrapped in
Chrome's `org.chromium.web-custom-data` pasteboard type. Pasting that back is
lossless, and Docs prefers it over the HTML when both are present. Measured
2026-08-15: a payload we write ourselves is accepted and saved, in a different
document, with the envelope stripped to `{"data": ..., "dct": "kix"}`.

This module translates our clipboard HTML into that payload. It reads the HTML
rather than the blocks on purpose: every decision the pipeline makes about
alignment, indents, list depth, stop rows and cell widths is already in the
HTML, so the two routes cannot disagree about *what* was decided, only about
how faithfully the destination lays it out. The payload is one more
representation on the pasteboard (C3): Word and Gmail never see it.

Format facts, each learned from a "Can't sync your changes" banner:

- The text is one string; every style is an array indexed by character offset.
  Paragraph, list, cell, row and table styles sit on the paragraph's `\\n`,
  the cell's `\\x1c`, the row's `\\x12`, the table's `\\x10`. Text style sits
  on the first character of each run.
- A table must have a paragraph on both sides of it. Docs' own copies always
  do; without one the server refuses the paste.
- Column widths: `col_wt` 0 with `col_wv` in points. `2` is stored but never
  laid out.
- Tab stops: `tbs_al` 0/1/2 for left/centre/right, `tbs_of` in points from
  the left margin. Indents: `ps_il` is the left indent and `ps_ifl` the
  first line's *absolute* position -- both 72 for a plain 1in indent.
- Glyph types read off a copied `1. / a. / i.` list: 9 bullet (`b_gs` holds
  the character), 10 decimal, 13 lower alpha, 15 lower roman. Upper alpha 12
  and upper roman 14 are a guess.
- A merged cell is `cell_cs`/`cell_rs` on the spanning cell **and every cell
  it covers still present**, holding one empty paragraph, with `cs` and `rs`
  both 0. Leaving the covered cells out draws the spanning cell short.
- A horizontal rule is a `-` in a paragraph of its own with a
  `horizontal_rule` slot on the `-`. A paragraph's top border (`ps_bt`) draws
  the same line without the extra line of white, so a rule between two blocks
  is emitted as the border of the block below.
- An image is an entity referring to a Google-hosted resource (`i_src`); a
  data URI is refused ("problem with the file itself"). Pictures cannot travel
  in this form and are reported dropped.

Undocumented, and Chrome-only. If Google changes it the payload is ignored,
not misread: Docs falls back to the HTML beside it.
"""

from __future__ import annotations

import copy
import json
import re
import struct
from html.parser import HTMLParser
from pathlib import Path

from .emit import html_text
from .model import fold

# Docs' default body: US Letter, 1in margins. Positions travel in points on
# this width because a fresh Docs document has no other ruler.
BODY_PT = 468.0

CUSTOM_DATA_TYPE = "org.chromium.web-custom-data"
SLICE_MIME = "application/x-vnd.google-docs-document-slice-clip+wrapped"

_TEMPLATE_PATH = Path(__file__).with_name("gdocs_template.json")
_TEMPLATE: dict | None = None


def _template() -> dict:
    global _TEMPLATE
    if _TEMPLATE is None:
        _TEMPLATE = json.loads(_TEMPLATE_PATH.read_text())
    return _TEMPLATE


def _default(kind: str) -> dict:
    return copy.deepcopy(_template()["defaults"][kind])


BULLETS = ["●", "○", "■"] * 3
GLYPH = {
    "decimal": 10,
    "lower-alpha": 13,
    "lower-roman": 15,
    "upper-alpha": 12,
    "upper-roman": 14,
}
# Docs draws a face it knows by name; anything else falls back to Arial. Our
# HTML states a stack, so the first name Docs is likely to know is chosen.
KNOWN_FONTS = {
    "times new roman", "arial", "helvetica", "georgia", "courier new",
    "calibri", "cambria", "verdana", "roboto", "lato", "open sans", "garamond",
    "trebuchet ms", "tahoma", "comic sans ms", "impact", "montserrat",
    "source sans pro", "merriweather", "playfair display", "oswald", "raleway",
    "pt sans", "ubuntu", "nunito", "poppins", "inter", "consolas", "courier",
    "times", "book antiqua", "century gothic", "franklin gothic", "gill sans",
    "helvetica neue",
}

BLOCK_TAGS = ("p", "ul", "ol", "table", "div", "hr")


# ---------------------------------------------------------------------------
# A small HTML tree. Our own dialect only: no entities beyond the standard
# ones, no scripts, no nesting the emitter does not produce.
# ---------------------------------------------------------------------------


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs=None, parent=None):
        self.tag = tag
        self.attrs = dict(attrs or {})
        self.children: list = []
        self.parent = parent

    def style(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for part in self.attrs.get("style", "").split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                out[k.strip().lower()] = v.strip()
        return out

    def find_all(self, tag: str):
        for c in self.children:
            if isinstance(c, Node):
                if c.tag == tag:
                    yield c
                yield from c.find_all(tag)

    def has_block(self) -> bool:
        return any(isinstance(c, Node) and c.tag in BLOCK_TAGS for c in self.children)


_VOID = {"br", "hr", "img", "meta"}


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.cur)
        self.cur.children.append(n)
        if tag not in _VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse(html: str) -> Node:
    t = _Tree()
    t.feed(html)
    return t.root


# ---------------------------------------------------------------------------
# Style helpers
# ---------------------------------------------------------------------------


def _pt(value: str, em: float = 11.0) -> float:
    m = re.match(r"(-?[\d.]+)\s*(pt|px|em|%)?", value.strip())
    if not m:
        return 0.0
    x = float(m.group(1))
    unit = m.group(2) or "pt"
    if unit == "px":
        return x * 0.75
    if unit == "em":
        return x * em
    return x


def _font_name(stack: str) -> str:
    """The name in our stack that Docs is likeliest to draw.

    Compared without spaces: the file says `CourierNew` and Docs knows
    `Courier New`. A stack ending in `monospace` with no known name gets
    Courier New rather than whatever comes first -- Docs has no SF Mono, and
    the fallback for an unknown name is Arial, which is how the I-20's
    typewritten values arrived proportional.
    """
    names = [n.strip().strip("'\"") for n in stack.split(",")]
    known = {k.replace(" ", ""): k for k in KNOWN_FONTS}
    for n in names:
        key = n.lower().replace(" ", "")
        if key == "times":
            return "Times New Roman"
        if key in known:
            return known[key].title() if known[key] not in ("pt sans",) else "PT Sans"
    generic = names[-1].lower() if names else ""
    if generic == "monospace":
        return "Courier New"
    if generic == "serif":
        return "Times New Roman"
    for n in names:
        if " " in n and n.lower() not in ("sans-serif", "serif", "monospace"):
            return n
    return names[0] if names else "Arial"


def _color(value: str) -> str | None:
    m = re.match(r"#([0-9a-fA-F]{6})", value.strip())
    if m:
        return "#" + m.group(1).lower()
    m = re.match(r"rgb\((\d+),\s*(\d+),\s*(\d+)\)", value.strip())
    if m:
        return "#%02x%02x%02x" % tuple(int(x) for x in m.groups())
    return None


def _text_style(ts: dict, css: dict[str, str]) -> dict:
    ts = copy.deepcopy(ts)
    if "font-weight" in css:
        w = css["font-weight"]
        ts["ts_bd"] = w == "bold" or (w.isdigit() and int(w) >= 600)
    if "font-style" in css:
        ts["ts_it"] = css["font-style"] == "italic"
    if "font-size" in css:
        ts["ts_fs"] = round(_pt(css["font-size"]), 1)
    if "font-family" in css:
        ts["ts_ff"] = _font_name(css["font-family"])
    if "color" in css and _color(css["color"]):
        ts["ts_fgc2"] = {"clr_type": 0, "hclr_color": _color(css["color"])}
    if "background-color" in css and _color(css["background-color"]):
        ts["ts_bgc2"] = {"clr_type": 0, "hclr_color": _color(css["background-color"])}
    if "text-decoration" in css:
        d = css["text-decoration"]
        ts["ts_un"] = "underline" in d
        ts["ts_st"] = "line-through" in d
    if "vertical-align" in css:
        va = css["vertical-align"]
        ts["ts_va"] = "sup" if va == "super" else "sub" if va == "sub" else "nor"
    if "font-variant" in css:
        ts["ts_sc"] = "small-caps" in css["font-variant"]
    return ts


def _border(colour: str | None, width: int, space: int = 0) -> dict:
    return {
        "brdr_c2": {"clr_type": 0, "hclr_color": colour},
        "brdr_w": width,
        "brdr_ls": 0,
        "brdr_s": space,
    }


# ---------------------------------------------------------------------------
# The builder
# ---------------------------------------------------------------------------


class _Builder:
    def __init__(self) -> None:
        self.text = ""
        self.para: dict[int, dict] = {}
        self.txt: dict[int, dict] = {}
        self.lst: dict[int, dict] = {}
        self.cell: dict[int, dict] = {}
        self.row: dict[int, dict] = {}
        self.tbl: dict[int, dict] = {}
        self.rule: dict[int, dict] = {}
        # Links are a slice of their own, not a text property: an entry with
        # the address where the link opens and a `null` where it closes.
        # Measured 2026-08-16 by copying an auto-linked URL out of Docs:
        # `{"lnks_link": {"lnk_type": 0, "ulnk_url": "https://..."}}` at the
        # first character, `{"lnks_link": null}` after the last.
        self.lnk: dict[int, dict] = {}
        self.entities: dict[str, dict] = {}
        self.pictures = 0
        self._n = 0
        self._last_ts: str | None = None
        # An <hr> between blocks becomes the top border of the paragraph after it.
        self._pending_rule: dict | None = None

    # -- runs and paragraphs ------------------------------------------------

    def _new_id(self) -> str:
        self._n += 1
        return f"kix.switch{self._n:04d}"

    def emit_run(self, s: str, ts: dict) -> None:
        if not s:
            return
        key = json.dumps(ts, sort_keys=True)
        if key != self._last_ts:
            self.txt[len(self.text)] = ts
            self._last_ts = key
        self.text += s

    def end_para(self, ps: dict, ls: dict | None = None) -> None:
        i = len(self.text)
        self.text += "\n"
        self.para[i] = ps
        self.lst[i] = ls if ls is not None else _default("list")

    def inline(self, node: Node, ts: dict) -> None:
        for c in node.children:
            if isinstance(c, str):
                # Tabs survive: where the page set one, Docs gets one.
                self.emit_run(re.sub(r"[ \r\n\f]+", " ", c), ts)
                continue
            t2 = _text_style(ts, c.style())
            if c.tag in ("b", "strong"):
                t2["ts_bd"] = True
            elif c.tag in ("i", "em"):
                t2["ts_it"] = True
            elif c.tag == "u":
                t2["ts_un"] = True
            elif c.tag in ("s", "strike", "del"):
                t2["ts_st"] = True
            elif c.tag == "sup":
                t2["ts_va"] = "sup"
            elif c.tag == "sub":
                t2["ts_va"] = "sub"
            elif c.tag == "br":
                self.emit_run("\x0b", ts)  # a line break inside a paragraph
                continue
            elif c.tag == "a" and c.attrs.get("href"):
                self.lnk[len(self.text)] = {
                    "lnks_link": {"lnk_type": 0, "ulnk_url": c.attrs["href"]}
                }
                self.inline(c, t2)
                self.lnk[len(self.text)] = {"lnks_link": None}
                continue
            elif c.tag == "img":
                self.pictures += 1
                continue
            elif c.tag in BLOCK_TAGS:
                self.block(c, ts, 0)
                continue
            self.inline(c, t2)

    def para_style(self, css: dict[str, str], ts: dict, in_list: bool = False, tabs=None) -> dict:
        ps = _default("paragraph")
        ps["ps_al"] = {"left": 0, "center": 1, "right": 2, "justify": 3}.get(
            css.get("text-align", "left"), 0
        )
        em = ts.get("ts_fs", 11.0)
        if "margin-left" in css and not in_list:
            ps["ps_il"] = round(_pt(css["margin-left"], em), 1)
        # `ps_ifl` is where the first line *starts*, not an offset from `ps_il`:
        # Docs writes both as 72 for a plain 1in indent. Left at 0 it put every
        # one-line indented paragraph on the margin.
        ps["ps_ifl"] = ps["ps_il"]
        if "text-indent" in css:
            ps["ps_ifl"] = round(ps["ps_il"] + _pt(css["text-indent"], em), 1)
        above = below = 0.0
        if "margin" in css:
            parts = css["margin"].split()
            if len(parts) == 4:
                above, below = _pt(parts[0], em), _pt(parts[2], em)
            elif len(parts) == 2:
                above = below = _pt(parts[0], em)
        if "margin-top" in css:
            above = _pt(css["margin-top"], em)
        if "margin-bottom" in css:
            below = _pt(css["margin-bottom"], em)
        ps["ps_sb"] = round(above, 1)
        ps["ps_sa"] = round(below, 1)
        ps["ps_ls"] = 1.0
        if "line-height" in css:
            try:
                ps["ps_ls"] = float(css["line-height"])
            except ValueError:
                pass
        if tabs:
            ps["ps_ts"] = {"cv": {"op": "set", "opValue": tabs}}
        if self._pending_rule is not None:
            ps["ps_bt"] = self._pending_rule
            self._pending_rule = None
        return ps

    def native_rule(self) -> None:
        """Docs' own horizontal line: a `-` paragraph with a rule slot."""
        self._pending_rule = None
        self.rule[len(self.text)] = {}
        self.emit_run("-", _default("text"))
        self.end_para(_default("paragraph"))

    def paragraph(self, node: Node, ts: dict) -> None:
        css = node.style()
        t2 = _text_style(ts, css)
        self.inline(node, t2)
        self.end_para(self.para_style(css, t2))

    # -- lists ---------------------------------------------------------------

    def list_definition(self, node: Node) -> str:
        css = node.style()
        kind = css.get("list-style-type") or node.attrs.get("type") or (
            "decimal" if node.tag == "ol" else "disc"
        )
        start = node.attrs.get("start", "")
        ent = _default("list_definition")
        for level in range(9):
            d = ent["le_nb"][f"nl_{level}"]
            d["b_il"] = 36.0 * (level + 1)
            d["b_ifl"] = d["b_il"] - 18.0
            if node.tag == "ol":
                d["b_gt"] = GLYPH.get(kind, 10)
                d["b_gf"] = f"%{level}."
                d["b_gs"] = ""
                d["b_a"] = 0
                d["b_sn"] = int(start) if start.isdigit() and level == 0 else 1
            else:
                d["b_gt"] = 9
                d["b_gf"] = f"%{level}"
                d["b_gs"] = BULLETS[level]
        lid = self._new_id()
        self.entities[lid] = ent
        return lid

    def list(self, node: Node, ts: dict, depth: int, lid: str | None = None) -> None:
        t_list = _text_style(ts, node.style())
        for li in node.children:
            # A list nested straight inside a list is the wrapper the emitter
            # builds for items whose parent lies outside the selection: no item
            # of its own, one level deeper.
            if isinstance(li, Node) and li.tag in ("ul", "ol"):
                self.list(li, t_list, depth + 1)
                continue
            if not isinstance(li, Node) or li.tag != "li":
                continue
            if lid is None:
                # Made for the first item, so a wrapper list defines nothing.
                lid = self.list_definition(node)
            lcss = li.style()
            t_li = _text_style(t_list, lcss)
            inline_nodes, sub = [], []
            for c in li.children:
                if isinstance(c, Node) and c.tag in BLOCK_TAGS:
                    sub.append(c)
                else:
                    inline_nodes.append(c)
            # A wrapper item with no marker and no text of its own exists to
            # hold a nested list at the right depth. It is not an item.
            # It still *is* a level: the list inside it is one deeper, which
            # is the whole reason the wrapper exists. Passed at the same depth,
            # the bomb-lab handout's dash items under "gdb" arrived as
            # top-level bullets in Docs' own form.
            if lcss.get("list-style") == "none" and not any(
                (isinstance(c, str) and c.strip()) or isinstance(c, Node) for c in inline_nodes
            ):
                for c in sub:
                    if c.tag in ("ul", "ol"):
                        self.list(c, t_li, depth + 1)
                    else:
                        self.block(c, t_li, depth + 1)
                continue
            # The item's own text is a `<p>` inside the `<li>` (see
            # `_list_item_html`): its face is the item's, and it is not a
            # block that follows the item.
            if not any(
                (isinstance(c, str) and c.strip()) or isinstance(c, Node)
                for c in inline_nodes
            ) and sub and sub[0].tag == "p":
                first = sub.pop(0)
                t_li = _text_style(t_li, first.style())
                inline_nodes = first.children
            holder = Node("span")
            holder.children = inline_nodes
            self.inline(holder, t_li)
            ls = _default("list")
            ls["ls_id"] = lid
            ls["ls_nest"] = depth
            ps = self.para_style(lcss, t_li, in_list=True)
            ps["ps_il"] = 36.0 * (depth + 1)
            ps["ps_ifl"] = ps["ps_il"] - 18.0
            self.end_para(ps, ls)
            for c in sub:
                if c.tag in ("ul", "ol"):
                    # A nested list of the same kind continues the same list.
                    self.list(c, t_li, depth + 1, lid if c.tag == node.tag else None)
                else:
                    self.block(c, t_li, depth + 1)

    # -- stop rows: a borderless table of single lines becomes tab stops --------

    @staticmethod
    def is_stop_rows(node: Node) -> bool:
        """A table whose cells hold only inline content is a stop row (see
        `_aligned_rows_html`); a cell holding a paragraph is a real table."""
        return not any(td.has_block() for td in node.find_all("td"))

    @staticmethod
    def _widths(tds: list[Node]) -> list[float]:
        widths = []
        for td in tds:
            w = td.style().get("width", td.attrs.get("width", "")).rstrip("%")
            try:
                widths.append(float(w))
            except ValueError:
                widths.append(0.0)
        total = sum(widths) or float(len(tds))
        if not sum(widths):
            widths = [1.0] * len(tds)
        return [w / total * 100.0 for w in widths]

    def stop_rows(self, node: Node, ts: dict) -> None:
        css = node.style()
        t_tab = _text_style(ts, css)
        # A stop-row table drawn at its own width in points and indented
        # (`_aligned_rows_html(width_pt=...)`, a level side-by-side region):
        # its stops are shares of that width, from that indent. Otherwise the
        # whole body, from the margin.
        total_pt = BODY_PT
        indent = 0.0
        if css.get("width", "").endswith("pt"):
            total_pt = min(_pt(css["width"]), BODY_PT)
            indent = _pt(css.get("margin-left", "0pt"))
        for tr in node.find_all("tr"):
            tds = [c for c in tr.children if isinstance(c, Node) and c.tag == "td"]
            if not tds:
                continue
            widths = self._widths(tds)
            tabs = []
            left = 0.0
            first_al = "left"
            for i, (td, w) in enumerate(zip(tds, widths)):
                al = td.style().get("text-align", "left")
                x0 = indent + total_pt * left / 100.0
                x1 = indent + total_pt * (left + w) / 100.0
                if i == 0:
                    first_al = al
                if al == "right":
                    tabs.append({"tbs_al": 2, "tbs_of": round(x1, 1), "tbs_le": 0})
                elif al == "center":
                    tabs.append({"tbs_al": 1, "tbs_of": round((x0 + x1) / 2, 1), "tbs_le": 0})
                elif i > 0:
                    tabs.append({"tbs_al": 0, "tbs_of": round(x0, 1), "tbs_le": 0})
                left += w
            for i, td in enumerate(tds):
                t_td = _text_style(t_tab, td.style())
                if i > 0 or first_al in ("right", "center"):
                    self.emit_run("\t", t_td)
                self.inline(td, t_td)
            ps = self.para_style(css, t_tab, tabs=tabs)
            ps["ps_al"] = 0
            self.end_para(ps)

    # -- tables ---------------------------------------------------------------

    def table(self, node: Node, ts: dict, depth: int) -> None:
        css = node.style()
        t_tbl = _text_style(ts, css)
        rows = list(node.find_all("tr"))
        if not rows:
            return
        ncols = 0
        widths: list[float] | None = None
        for tr in rows:
            tds = [c for c in tr.children if isinstance(c, Node) and c.tag == "td"]
            n = sum(int(td.attrs.get("colspan", 1)) for td in tds)
            ncols = max(ncols, n)
            if widths is None and tds and all(
                int(td.attrs.get("colspan", 1)) == 1 for td in tds
            ):
                ws = self._widths(tds)
                if len(ws) == n:
                    widths = ws
        if not ncols:
            return
        table_w = 100.0
        if css.get("width", "").endswith("%"):
            table_w = float(css["width"].rstrip("%"))
        total_pt = BODY_PT * table_w / 100.0
        if css.get("width", "").endswith("pt"):
            # A layout-column table states its width in points (`_table_html`).
            total_pt = min(_pt(css["width"]), BODY_PT)
        if widths and len(widths) == ncols:
            col_pts = [total_pt * w / 100.0 for w in widths]
        else:
            col_pts = [total_pt / ncols] * ncols

        if self._pending_rule is not None:
            # A border belongs to a paragraph; the next one is inside a cell.
            self.native_rule()
        hidden = "hidden" in css.get("border", "") or node.attrs.get("border") == "0"
        tbl = _default("tbl")
        tbl["tbls_cols"] = {"cv": {"op": "set", "opValue": [
            {"col_wt": 0, "col_wv": round(w, 1),
             "col_tf": {"ttf_n": "", "ttf_vn": 0}, "col_tdt": {"tdt_v": 0}}
            for w in col_pts
        ]}}
        tbl["tbls_bw"] = 0 if hidden else 1
        if "margin-left" in css:
            tbl["tbls_in"] = round(_pt(css["margin-left"]), 1)
        self.tbl[len(self.text)] = tbl
        self.text += "\x10"
        # Cells a span from a row above still covers, by column. A covered cell
        # is emitted empty with cs and rs both 0 (see the module docstring).
        covered_below: dict[int, int] = {}
        bare_below: set[int] = set()
        for tr in rows:
            self.row[len(self.text)] = _default("row")
            self.text += "\x12"
            tds = [c for c in tr.children if isinstance(c, Node) and c.tag == "td"]
            col = 0
            queue = list(tds)
            while col < ncols:
                if covered_below.get(col, 0) > 0:
                    covered_below[col] -= 1
                    self._covered_cell(col in bare_below)
                    col += 1
                    continue
                if not queue:
                    self._covered_cell()
                    col += 1
                    continue
                td = queue.pop(0)
                st = td.style()
                cell = _default("cell")
                cs = int(td.attrs.get("colspan", 1))
                rs = int(td.attrs.get("rowspan", 1))
                cell["cell_cs"] = cs
                cell["cell_rs"] = rs
                b = st.get("border", "")
                # A cell stating its own solid border draws it whatever the
                # table says: a band of drawn boxes is a borderless scaffold
                # (`_box_grid_html`) whose cells each carry the box's border.
                own = bool(b) and "hidden" not in b and "none" not in b
                bare = (hidden and not own) or "hidden" in b or "none" in b or not b
                if bare:
                    for side in ("cell_bt", "cell_bb", "cell_bl", "cell_br"):
                        cell[side] = _border(None, 0)
                        if not hidden:
                            # A borderless cell in a drawn table -- the text
                            # set beside a table (`Table.beside`) -- must say
                            # so, or Docs draws the table's border round it.
                            cell[side + "_i"] = False
                else:
                    m = re.search(r"#([0-9a-fA-F]{6})", b)
                    colour = "#" + m.group(1).lower() if m else "#000000"
                    for side in ("cell_bt", "cell_bb", "cell_bl", "cell_br"):
                        cell[side] = _border(colour, 1)
                        # Stated, not inherited: with `_i` left true Docs draws
                        # the table's border (none, on a scaffold) and the
                        # cell's own value is ignored -- six KPI cards arrived
                        # frameless.
                        cell[side + "_i"] = False
                # A side stated on its own -- a framed layout table draws the
                # box's border on its outer edges only (`_cell_html`'s frame).
                for css_side, key in (("top", "cell_bt"), ("bottom", "cell_bb"),
                                      ("left", "cell_bl"), ("right", "cell_br")):
                    one = st.get(f"border-{css_side}", "")
                    if one and "none" not in one and "hidden" not in one:
                        m = re.search(r"#([0-9a-fA-F]{6})", one)
                        cell[key] = _border("#" + m.group(1).lower() if m else "#000000", 1)
                        cell[key + "_i"] = False
                if "background-color" in st and _color(st["background-color"]):
                    cell["cell_bgc2"] = {
                        "clr_type": 0, "hclr_color": _color(st["background-color"])
                    }
                pad = st.get("padding", "").split()
                if pad:
                    vertical = _pt(pad[0])
                    horizontal = _pt(pad[1]) if len(pad) > 1 else vertical
                    cell["cell_pt"] = cell["cell_pb"] = round(vertical, 1)
                    cell["cell_pl"] = cell["cell_pr"] = round(horizontal, 1)
                for side, key in (("top", "cell_pt"), ("bottom", "cell_pb"),
                                  ("left", "cell_pl"), ("right", "cell_pr")):
                    if f"padding-{side}" in st:
                        cell[key] = round(_pt(st[f"padding-{side}"]), 1)
                self.cell[len(self.text)] = cell
                self.text += "\x1c"
                t_td = _text_style(t_tbl, st)
                if td.has_block():
                    before = len(self.text)
                    for c in td.children:
                        if isinstance(c, Node) and c.tag in BLOCK_TAGS:
                            self.block(c, t_td, depth)
                        else:
                            holder = Node("span")
                            holder.children = [c]
                            self.inline(holder, t_td)
                    if len(self.text) == before or not self.text.endswith("\n"):
                        self.end_para(self.para_style(st, t_td))
                else:
                    self.inline(td, t_td)
                    self.end_para(self.para_style(st, t_td))
                stated_bare = bare and not hidden
                for k in range(1, cs):
                    self._covered_cell(stated_bare)
                    if rs > 1:
                        covered_below[col + k] = rs - 1
                        if stated_bare:
                            bare_below.add(col + k)
                if rs > 1:
                    covered_below[col] = rs - 1
                    if stated_bare:
                        bare_below.add(col)
                col += cs
        self.text += "\x11"
        self.end_para(_default("paragraph"))

    def _covered_cell(self, bare: bool = False) -> None:
        """A cell a span from above or the left still covers.

        `bare`: the spanning cell states no border of its own, so these must
        say the same -- left to inherit the table's, Docs drew a frame down
        the right and along the bottom of the text set beside a drawn table.
        """
        cell = _default("cell")
        cell["cell_cs"] = 0
        cell["cell_rs"] = 0
        for side in ("cell_bt", "cell_bb", "cell_bl", "cell_br"):
            cell[side] = _border(None, 0)
            if bare:
                cell[side + "_i"] = False
        self.cell[len(self.text)] = cell
        self.text += "\x1c"
        self.end_para(_default("paragraph"))

    # -- blocks -----------------------------------------------------------------

    def block(self, node: Node, ts: dict, depth: int) -> None:
        if node.tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.paragraph(node, ts)
        elif node.tag in ("ul", "ol"):
            self.list(node, ts, depth)
        elif node.tag == "table":
            if self.is_stop_rows(node):
                self.stop_rows(node, ts)
            else:
                self.table(node, ts, depth)
        elif node.tag == "hr":
            self._pending_rule = _border("#000000", 1, space=1)
        elif node.tag in ("div", "root", "body", "html", "span"):
            t2 = _text_style(ts, node.style())
            if node.tag == "div" and not node.has_block():
                if any(
                    (isinstance(c, str) and c.strip()) or isinstance(c, Node)
                    for c in node.children
                ):
                    self.paragraph(node, ts)
                return
            for c in node.children:
                if isinstance(c, Node):
                    self.block(c, t2, depth)
                elif c.strip():
                    self.emit_run(re.sub(r"\s+", " ", c), t2)
                    self.end_para(_default("paragraph"))
        elif node.tag in ("meta", "img", "style", "title", "head"):
            return
        else:
            self.paragraph(node, ts)

    # -- output -----------------------------------------------------------------

    def finish(self) -> None:
        """Docs' own copies never begin or end on a table."""
        if self._pending_rule is not None:
            self.native_rule()
        if not self.text:
            return
        if self.text.endswith("\x11\n"):
            self.end_para(_default("paragraph"))
        if self.text.startswith("\x10"):
            for name in ("para", "txt", "lst", "cell", "row", "tbl", "rule", "lnk"):
                d = getattr(self, name)
                setattr(self, name, {i + 1: v for i, v in d.items()})
            self.text = "\n" + self.text
            self.para[0] = _default("paragraph")
            self.lst[0] = _default("list")
            self.txt[0] = _default("text")

    def resolved(self) -> dict:
        r = copy.deepcopy(_template()["resolved"])
        n = len(self.text)
        r["dsl_spacers"] = self.text

        def arr(d: dict[int, dict]) -> list:
            out: list = [None] * n
            for i, v in d.items():
                if i < n:
                    out[i] = v
            return out

        for s in r["dsl_styleslices"]:
            t = s["stsl_type"]
            if t == "text":
                s["stsl_styles"] = arr(self.txt)
                if n and s["stsl_styles"][0] is None:
                    s["stsl_styles"][0] = _default("text")
            elif t == "paragraph":
                s["stsl_styles"] = arr(self.para)
            elif t == "list":
                s["stsl_styles"] = arr(self.lst)
            elif t == "cell":
                s["stsl_styles"] = arr(self.cell)
            elif t == "row":
                s["stsl_styles"] = arr(self.row)
            elif t == "tbl":
                s["stsl_styles"] = arr(self.tbl)
            elif t == "horizontal_rule":
                s["stsl_styles"] = arr(self.rule)
            elif t == "link" and self.lnk:
                s["stsl_styles"] = arr(self.lnk)
                if n and s["stsl_styles"][0] is None:
                    s["stsl_styles"][0] = {"lnks_link": None}
        r["dsl_entitymap"] = self.entities
        r["dsl_entitytypemap"] = {k: "list" for k in self.entities}
        return r


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------


def slice_from_html(html: str) -> tuple[dict, str, int]:
    """Docs' document-slice model for our HTML, the text it carries, and how
    many pictures the HTML had that the model cannot carry."""
    b = _Builder()
    b.block(parse(html), _default("text"), 0)
    b.finish()
    return {"resolved": b.resolved()}, b.text, b.pictures


def _s16(s: str) -> bytes:
    out = struct.pack("<I", len(s)) + s.encode("utf-16-le")
    while len(out) % 4:
        out += b"\0"
    return out


def custom_data(pairs: list[tuple[str, str]]) -> bytes:
    """Chrome's `org.chromium.web-custom-data`: a Pickle of UTF-16 pairs."""
    body = struct.pack("<I", len(pairs))
    for k, v in pairs:
        body += _s16(k) + _s16(v)
    return struct.pack("<I", len(body)) + body


def read_custom_data(blob: bytes) -> dict[str, str]:
    """The inverse, for tests and for reading what Docs itself copied."""
    pos = 4
    (count,) = struct.unpack_from("<I", blob, pos)
    pos += 4
    out: dict[str, str] = {}

    def s16() -> str:
        nonlocal pos
        (n,) = struct.unpack_from("<I", blob, pos)
        pos += 4
        s = blob[pos : pos + 2 * n].decode("utf-16-le")
        pos += 2 * n
        pos = (pos + 3) & ~3
        return s

    for _ in range(count):
        k = s16()
        out[k] = s16()
    return out


def docs_payload(html: str) -> tuple[bytes | None, str, int]:
    """The pasteboard blob for Docs (or None), the reason if none, and the
    number of pictures the form could not carry (SR-2).

    The payload is checked the same way every other representation is (SR-1):
    its visible characters must be the rich form's, in order. A payload that
    says something else is not offered -- Docs would take it silently.
    """
    if not html:
        return None, "no rich form", 0
    inner, text, pictures = slice_from_html(html)
    # The rule character stands for a drawn line, not text.
    text = "".join(
        c for i, c in enumerate(text) if not (c == "-" and _is_rule(inner, i))
    )
    carried = re.sub(r"[\x10\x11\x12\x1c\x0b]", "", text)
    # Against the HTML's own visible text, not the plain form: the plain form
    # writes list markers out (`added_markers`) and the HTML draws them, and
    # this payload draws them too.
    if fold(carried) != fold(html_text(html)):
        return None, "the Docs form's characters differ from the rich form's", pictures
    outer = {"data": json.dumps(inner), "dct": "kix"}
    return custom_data([(SLICE_MIME, json.dumps(outer))]), "", pictures


def _is_rule(inner: dict, index: int) -> bool:
    for s in inner["resolved"]["dsl_styleslices"]:
        if s["stsl_type"] == "horizontal_rule":
            styles = s["stsl_styles"]
            return index < len(styles) and styles[index] is not None
    return False
