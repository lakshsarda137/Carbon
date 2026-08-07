#!/usr/bin/env python3
"""Prove each new assertion is load-bearing.

CLAUDE.md: a new assertion must be run against the unfixed code and seen to
fail, or it manufactures confidence. `switch/` is not in git, so rather than
reverting the tree this disables one mechanism at a time -- in a fresh
interpreter each time -- and requires the assertions that depend on it to go
red. That is the stronger form of the same check: it shows *which* mechanism
each assertion is sensitive to, not merely that something changed.

    python3 mutate.py            # drive every mutation
    python3 mutate.py <name>     # one mutation, prints JSON (used by the driver)
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


# --- mutations: each restores the behaviour that was wrong ------------------


def off_bands():
    from switch import evidence

    evidence.find_bands = lambda backdrop, base: []


def off_region_backdrop():
    """The old behaviour: one colour, for the whole selection."""
    from switch import emit

    emit.Shading.behind = lambda self, bbox: self.page


def off_rendered_colour():
    """Trust the fill the content stream declares instead of the page."""
    from switch import evidence

    evidence.Backdrop.color_of = lambda self, i: self.fills[i].color


def off_vertical_bounding():
    """The old rule: split a lattice wherever the row spacing jumps."""
    import statistics

    from switch import structure

    original = structure._stroked_lattices

    def spaced(rules, base):
        out = []
        for lat in original(rules, base):
            gaps = [b - a for a, b in zip(lat.edges, lat.edges[1:])]
            if len(gaps) < 2:
                out.append(lat)
                continue
            typical = statistics.median(gaps)
            run = [lat.edges[0]]
            for gap, edge in zip(gaps, lat.edges[1:]):
                if typical > 0 and gap > max(typical * 3.0, base * 6.0):
                    if len(run) >= 3:
                        out.append(structure.Lattice(run, lat.left, lat.right,
                                                     lat.columns, lat.method))
                    run = [edge]
                else:
                    run.append(edge)
            if len(run) >= 3:
                out.append(structure.Lattice(run, lat.left, lat.right,
                                             lat.columns, lat.method))
        return out

    structure._stroked_lattices = spaced


def off_narrow_rule_skip():
    """The old grouping: a rule of any other extent ends the group."""
    from switch import structure

    def naive(horizontals):
        groups = [[horizontals[0]]]
        for rule in horizontals[1:]:
            previous = groups[-1][-1]
            overlap = min(previous[2], rule[2]) - max(previous[1], rule[1])
            width = max(previous[2] - previous[1], rule[2] - rule[1])
            if width > 0 and overlap >= width * 0.7:
                groups[-1].append(rule)
            else:
                groups.append([rule])
        return groups

    structure._extent_groups = naive


def off_inner_families():
    """The old grouping: a rule inside the group's extent is thrown away.

    Which is right for an underline and wrong for a table drawn under a wider
    section rule, and the rule alone cannot say which it is.
    """
    from switch import structure

    def discard(horizontals):
        span = lambda r: r[2] - r[1]  # noqa: E731
        groups = [[horizontals[0]]]
        for rule in horizontals[1:]:
            widest = max(groups[-1], key=span)
            if structure._shares_extent(widest, rule):
                groups[-1].append(rule)
            elif widest[1] - 2 <= rule[1] and rule[2] <= widest[2] + 2:
                continue
            else:
                groups.append([rule])
        return groups

    structure._extent_groups = discard


def off_divider_run_split():
    """Leave a span MuPDF merged across a drawn cell edge in one piece."""
    from switch import evidence

    evidence.split_at_dividers = lambda doc, pageno, runs, rules: runs


def off_rule_clustering():
    """The old merge: one chained pass over position and extent together.

    Which let the second long edge of a doubled rule reach back across the
    break at a column divider, and fuse rules that are not one rule.
    """
    from switch import evidence

    def chained(segments, tol=2.0, crossing=()):
        if not segments:
            return []
        segments = sorted(segments)
        merged = [list(segments[0])]
        for pos, a, b in segments[1:]:
            last = merged[-1]
            if abs(pos - last[0]) <= tol and a <= last[2] + tol:
                last[1] = min(last[1], a)
                last[2] = max(last[2], b)
            else:
                merged.append([pos, a, b])
        return [tuple(m) for m in merged]

    evidence._merge_collinear = chained


def off_rule_join_marks():
    """Offer the square fills that close a drawn border's corners as bullets."""
    from switch import evidence

    evidence._on_rule = lambda rect, rules: False


def off_row_reading_order():
    """The old row sort: purely left to right, ignoring the vertical."""
    from switch import structure

    original = structure.cluster_rows
    calls = {"n": 0}

    def flat(lines, tol_factor=0.5):
        # Only the row-ordering call inside a lattice is changed; reading order
        # elsewhere still needs the real thing.
        calls["n"] += 1
        frame = sys._getframe(1)
        if frame.f_code.co_name == "_lattice_candidate":
            return [sorted(lines, key=lambda l: l.bbox[0])]
        return original(lines, tol_factor)

    structure.cluster_rows = flat


def off_pua_markers():
    """The old marker class: Unicode bullets only."""
    import re

    from switch import structure

    bullets = "•‣▪●◦⁃∙·\\*–—"
    pattern = (
        rf"^\s*([{bullets}]|\(?\d{{1,3}}[.)]|\(?[a-zA-Z][.)]|[ivxIVX]{{1,5}}[.)])"
    )
    structure._MARKER = re.compile(pattern + r"\s+")
    structure._BARE_MARKER = re.compile(pattern + r"\s*$")
    structure.BULLET_GLYPH = re.compile(r"^[•‣▪●◦⁃∙]$")


def off_symbol_report():
    """Stop reporting glyphs that will paste as empty boxes (SR-2)."""
    from switch import emit

    emit.unrenderable = lambda text: 0


def off_cell_flow():
    """The old cell: every line concatenated into one string."""
    from switch import emit

    def flat(cell, ruled, scale=1.0, shading=None, row_box=None, marks=None):
        style = {"padding": "3px 6px", "vertical-align": "top"}
        if ruled:
            style["border"] = "1px solid #808080"
        background = (
            shading.behind(emit._box(cell, row_box))
            if shading and (cell or row_box)
            else None
        )
        if background is not None:
            style["background-color"] = f"#{background:06x}"
        if not cell:
            return f"<td{emit._style_attr(style)}></td>", "", "", ""
        base = emit._dominant([r for l in cell for r in l.runs], scale)
        style.update(base)
        pairs = emit._line_pairs(cell)
        inner = emit._shade(emit._inline(pairs, base, scale), background)
        return (
            f"<td{emit._style_attr(style)}>{inner}</td>",
            "".join(t for _, t in pairs),
            "",
            "",
        )

    emit._cell_html = flat


def off_underline_bounds():
    """The old attribution: any rule near the baseline that spans the run."""
    from switch import evidence

    evidence.UNDERLINE_OVERHANG = 1e9
    evidence._one_off = lambda rules: rules


def off_ordered_lists():
    """The old list markup: everything is a bulleted list."""
    from switch import emit

    emit._list_html = lambda items, bodies, attr: (
        f"<ul{attr}>" + "".join(bodies) + "</ul>",
        "",
    )


def off_spreadsheet_hotkey():
    """The old binding: one hotkey, so the grid profile is unreachable."""
    from switch import daemon

    daemon.PROFILE_FOR_KEY = {daemon.KEY_C: "document"}


def off_grid_profile():
    """The old behaviour: a spreadsheet got the document form, blank rows and all."""
    from switch import emit

    emit.render_grid = lambda blocks, warnings=None: emit.render(blocks, warnings)


def off_one_vertical_bridge():
    """The old bridge: any single vertical joins two rules into one grid."""
    from switch import structure

    structure._bridged = lambda verticals, left, right, upper, lower: any(
        left - 2 <= x <= right + 2 and y0 <= upper + 2 and y1 >= lower - 2
        for x, y0, y1 in verticals
    )


def off_hidden_borders():
    """The old declaration: `border:none` and no attribute at all."""
    from switch import emit

    original = emit._document

    def weak(*args, **kwargs):
        doc, text, dropped, added, notes = original(*args, **kwargs)
        doc = doc.replace('<table border="0"', "<table")
        doc = doc.replace('<table border="1"', "<table")
        doc = doc.replace("border:hidden", "border:none")
        return doc, text, dropped, added, notes

    emit._document = weak


def off_side_by_side():
    """The old order: by baseline across the whole width, so blocks interleave."""
    from switch import structure

    structure._side_by_side = lambda lines, base: None


def off_alignment():
    """The old placement: a centred line reproduced as a left indent."""
    from switch import emit

    emit._alignment = lambda p, left_origin, right_edge: ""


def off_point_indents():
    """The old unit: geometry measured in points, written as pixels."""
    import re

    from switch import emit

    original = emit._paragraph_html

    def pixels(*args, **kwargs):
        return re.sub(
            r"(margin-left:[\d.]+)pt", r"\1px", original(*args, **kwargs)
        )

    emit._paragraph_html = pixels


def off_merged_rows():
    """The old markup: a table of its own for every tab-stop line."""
    from switch import emit

    original = emit._aligned_rows_html

    emit._aligned_rows_html = (
        lambda paragraphs, scale, shading, left=None, span=None: "".join(
            original([p], scale, shading, left, span) for p in paragraphs
        )
    )


def off_symbol_decode():
    """The old decision: every private-use glyph travels unchanged.

    Only the rewrite at extraction is disabled. Emptying the table as well would
    also change what the assertions expect, and an assertion that moves with the
    mutation cannot detect it.
    """
    from switch import evidence

    evidence.is_symbol_font = lambda name, family="": False


def off_symbol_face_test():
    """The old face test: any name beginning "symbol", so icon faces too."""
    from switch import evidence, model

    loose = lambda name, family="": (
        family == "symbol" or model.clean_font_name(name).lower().startswith("symbol")
    )
    model.is_symbol_font = loose
    evidence.is_symbol_font = loose


def off_scripts():
    """The old reading: a subscript is a line of its own, in its own typeface."""
    from switch import structure

    structure.script_beside = lambda prev, line: ""


def off_abutting_pieces():
    """The old test: pieces are one line only with a clear point of white between."""
    from switch import structure

    structure.same_visual_line = lambda prev, line: (
        min(prev.bbox[3], line.bbox[3]) - max(prev.bbox[1], line.bbox[1])
        > 0.5
        * min(prev.bbox[3] - prev.bbox[1], line.bbox[3] - line.bbox[1])
        and line.bbox[0] > prev.bbox[2] + 1.0
    )


def off_script_row_banding():
    """The old banding: rows grouped on where a box starts, whatever its size."""
    from switch import structure

    structure._rides_in_band = lambda ref, l: False


def off_wide_gap_tab_stop():
    """The old rule: any gap at all between two pieces means a tab stop."""
    from switch import structure

    structure.set_apart = lambda prev, line: line.bbox[0] > prev.bbox[2] + 1.0


def off_glyph_recovery():
    """The old behaviour: an unknown character travels as the placeholder."""
    from switch import glyphs

    glyphs.recover = (
        lambda doc, pageno, runs, allow_inference=False, settings=None:
        glyphs.Recovery(runs)
    )


def off_glyph_font_tables():
    """The old rung: the embedded font's own tables are never consulted."""
    from switch import glyphs

    glyphs.Resolver.deterministic = lambda self, tt, gid: None


def off_glyph_verification():
    """The old danger: whatever the model says is shipped unverified."""
    from switch import glyphs

    glyphs.verify_shape = lambda glyph, char: True


def off_glyph_blank_space():
    """The old reading: an inkless glyph is as unknown as any other."""
    from switch import glyphs

    glyphs.BLANK_ADVANCE = float("inf")


def off_box_containers():
    """The old reading: no such thing as a drawn enclosure."""
    from switch import evidence

    evidence.extract_boxes = lambda doc, pageno: []


def off_box_border_model():
    """The old scaffold: border-collapse, under which hidden erases the boxes."""
    from switch import emit

    original = emit._box_grid_html

    def collapsed(*args, **kwargs):
        html, texts, dropped, added, notes = original(*args, **kwargs)
        return (
            html.replace("border-collapse:separate", "border-collapse:collapse"),
            texts, dropped, added, notes,
        )

    emit._box_grid_html = collapsed


def off_pictures():
    """The old behaviour: images are skipped entirely."""
    from switch import evidence

    evidence.extract_pictures = lambda doc, pageno: []


def off_merged_row_dividers():
    """The old rule: only an unbroken vertical counts as a column divider."""
    from switch import structure

    structure._divider_coverage = lambda intervals, top, bottom: max(
        (min(y1, bottom) - max(y0, top) for y0, y1 in intervals), default=0.0
    )


def off_stop_rows():
    """The old markup: a line arranged to stops is a paragraph with tabs."""
    from switch import emit

    emit._stop_row = lambda p: False


def off_stop_widths():
    """The old cells: sized by their content, not the document's stops."""
    import re

    from switch import emit

    original = emit._aligned_rows_html

    def unsized(*args, **kwargs):
        return re.sub(r"width:[\d.]+%;?", "", original(*args, **kwargs))

    emit._aligned_rows_html = unsized


MUTATIONS = {
    "inner-families": (off_inner_families, [
        "grid under a rule: the subject table is one table",
        "grid under a rule: all eleven rows survive",
        "grid under a rule: every row is three cells",
        "grid under a rule: a row is three cells, not one paragraph",
        "grid under a rule: no row boundary escapes as a divider",
        "grid under a rule: the whole page keeps the table too",
        "grid under a rule: three grids side by side are three tables",
    ]),
    "divider-run-split": (off_divider_run_split, [
        "grid under a rule: the header splits at the drawn divider",
        "grid under a rule: Subject Name is its own cell",
    ]),
    "rule-clustering": (off_rule_clustering, [
        "grid under a rule: a boundary shared across grids stays each grid's own",
    ]),
    "rule-join-marks": (off_rule_join_marks, [
        "grid under a rule: a box corner is not a bullet",
    ]),
    "glyph-recovery": (off_glyph_recovery, [
        "unknown glyphs: the hyphen is recovered from the font's own tables",
        "unknown glyphs: no replacement character reaches the destination",
        "unknown glyphs: model rung: the hyphens arrive as hyphens",
    ]),
    "glyph-font-tables": (off_glyph_font_tables, [
        "unknown glyphs: the hyphen is recovered from the font's own tables",
        "unknown glyphs: the en dash likewise",
        "unknown glyphs: no model was needed",
    ]),
    "glyph-verification": (off_glyph_verification, [
        "unknown glyphs: a wrong answer is rejected, not shipped",
        "unknown glyphs: model rung: a look-alike answer lands on the member "
        "the glyph measures as",
    ]),
    "glyph-blank-space": (off_glyph_blank_space, [
        "unknown glyphs: exam paper: inkless advancing glyphs become spaces",
        "unknown glyphs: exam paper: none is left as a placeholder",
    ]),
    "box-containers": (off_box_containers, [
        "drawn boxes: all four boxes arrive with their borders",
        "drawn boxes: boxes beside each other stay beside each other",
        "drawn boxes: content of different boxes never shares a line",
        "drawn boxes: a box reads as its own document, top to bottom",
    ]),
    "box-border-model": (off_box_border_model, [
        "drawn boxes: the box border survives conflict resolution (separate model)",
    ]),
    "pictures": (off_pictures, [
        "merged row dividers: the logo travels with the page",
    ]),
    "merged-row-dividers": (off_merged_row_dividers, [
        "merged row dividers: the day's schedule is one table, not fragments",
        "merged row dividers: no cell fragment becomes a row of its own",
        "merged row dividers: a cell keeps its whole document",
    ]),
    "stop-rows": (off_stop_rows, [
        "stop geometry: Qty is set at the document's own stop",
        "stop geometry: the address columns share the document's boundary",
        "stop geometry: no literal tab survives inside a stop row",
        "stop geometry: consecutive stop rows share one table",
    ]),
    "stop-widths": (off_stop_widths, [
        "stop geometry: Qty is set at the document's own stop",
        "stop geometry: the address columns share the document's boundary",
    ]),
    "symbol-decode": (off_symbol_decode, [
        "equation scripts: the multiplication signs arrive as real characters",
        "equation scripts: no private-use codepoint reaches the destination",
        "equation scripts: so nothing is reported as unrenderable",
        "symbol fonts: content: every glyph arrives as the character Symbol says it is",
        "symbol fonts: content: none is left as a private-use codepoint",
        "symbol fonts: content: and nothing is reported as unrenderable",
    ]),
    "symbol-face-test": (off_symbol_face_test, [
        "symbol fonts: only Symbol is decoded; a face with an arbitrary encoding is not",
    ]),
    "scripts": (off_scripts, [
        "equation scripts: every base keeps its own subscript",
        "equation scripts: and they run in the document's order",
        "equation scripts: nothing separates a base from its script",
        "equation scripts: each subscript is rendered as one",
    ]),
    "abutting-pieces": (off_abutting_pieces, [
        "equation scripts: the formula arrives as one line",
    ]),
    # Two mechanisms close this one independently -- a decoded "x" is not in any
    # marker class, and a piece with text to its left does not open a line -- so
    # no single mutation can redden it. Restoring both is what shows it is real.
    "abutting-pieces+symbol-decode": (
        lambda: (off_abutting_pieces(), off_symbol_decode()),
        ["equation scripts: a multiplication sign is not read as a bullet"],
    ),
    "script-row-banding": (off_script_row_banding, [
        "equation scripts: whole page: each subscript stays on its base's row",
    ]),
    "wide-gap-tab-stop": (off_wide_gap_tab_stop, [
        "equation scripts: no tab stop is invented between adjacent glyphs",
    ]),
    "bands": (off_bands, [
        "banded table: both checklists are tables",
        "banded table: every row is a real grid row",
        "banded table: the dark header keeps its own backdrop",
    ]),
    "region-backdrop": (off_region_backdrop, [
        "banded table: the dark header keeps its own backdrop",
        "banded table: the header is not painted with the page tint",
        "banded table: row bands are reproduced",
        "partial boundaries: a partial band keeps its row colours",
    ]),
    "rendered-colour": (off_rendered_colour, [
        "banded table: bands carry the colour the page draws",
    ]),
    "vertical-bounding": (off_vertical_bounding, [
        "cells hold documents: the schedule is one table",
        "cells hold documents: no row falls out of the table",
    ]),
    "narrow-rule-skip": (off_narrow_rule_skip, [
        "cells hold documents: the schedule is one table",
        "cells hold documents: no row falls out of the table",
    ]),
    "row-reading-order": (off_row_reading_order, [
        "cells hold documents: a cell's items keep their order down the page",
    ]),
    "pua-markers": (off_pua_markers, [
        "cells hold documents: a cell holding a list renders it as a list",
        "cells hold documents: no unrenderable glyph reaches the output",
        "partial boundaries: list inside a cell: no unrenderable glyph",
    ]),
    "symbol-report": (off_symbol_report, [
        "symbol fonts: and the fact that it will not render is reported",
    ]),
    "cell-flow": (off_cell_flow, [
        "cells hold documents: a cell holding a list renders it as a list",
        "cells hold documents: no unrenderable glyph reaches the output",
        "cells hold documents: a cell's items keep their order down the page",
    ]),
    "underline-bounds": (off_underline_bounds, [
        "cells hold documents: underlines are the document's own",
    ]),
    "ordered-lists": (off_ordered_lists, [
        "ordered list: a numbered list is an ordered list",
        "ordered list: it is not turned into bullets",
        "ordered list: it resumes at the document's own number",
    ]),
    "spreadsheet-hotkey": (off_spreadsheet_hotkey, [
        "spreadsheet profile: a distinct hotkey selects the spreadsheet profile",
    ]),
    "grid-profile": (off_grid_profile, [
        "spreadsheet profile: no row is blank",
        "spreadsheet profile: no document furniture reaches the sheet",
        "spreadsheet profile: the html and the text agree on how many rows",
    ]),
    # Two mechanisms close this one independently, so neither reddens it alone.
    # A cell needs two verticals -- and, since rules stopped being chained
    # across breaks, the invoice's page border no longer arrives as one
    # segment running the whole height of the body, so there is nothing left
    # for a one-vertical bridge to chain the grids through either.
    "one-vertical-bridge+rule-clustering": (
        lambda: (off_one_vertical_bridge(), off_rule_clustering()),
        [
            "page border lattice: the perforation notice is not a table cell",
            "page border lattice: the remittance heading is not a table cell",
        ],
    ),
    "hidden-borders": (off_hidden_borders, [
        "resume tab stops: every table on this page declares no border",
        "resume tab stops: and says so in a form border-collapse cannot override",
        "banded table: a banded table declares no border",
        "rotated ruled table: a ruled table declares its border",
        "side by side blocks: nothing on the stub is drawn as a grid",
    ]),
    "side-by-side": (off_side_by_side, [
        "side by side blocks: the payee block is contiguous",
        "side by side blocks: no payee line falls inside the amounts block",
        "side by side blocks: the customer name does not land between Due Date",
    ]),
    "alignment": (off_alignment, [
        "resume tab stops: the centred header lines are centred",
        "resume tab stops: no line is placed by an indent",
        "corpus invariant: centred lines are found across the corpus",
    ]),
    "point-indents": (off_point_indents, [
        "corpus invariant: indents are stated in points, not pixels",
    ]),
    "merged-rows": (off_merged_rows, [
        "resume tab stops: no two tab-stop tables are left adjacent",
        "resume tab stops: consecutive tab-stop pairs share one table",
    ]),
}


def run_all() -> dict[str, bool]:
    import regression as R

    out: dict[str, bool] = {}
    for name, case in R.CASES:
        try:
            for description, ok in case():
                out[f"{name}: {description}"] = ok
        except Exception as exc:
            out[f"{name}: raised {exc!r}"] = False
    return out


def child(name: str) -> None:
    if name != "baseline":
        MUTATIONS[name][0]()
    print(json.dumps(run_all()))


def main() -> int:
    base = json.loads(
        subprocess.run([sys.executable, __file__, "baseline"],
                       capture_output=True, text=True, check=True).stdout
    )
    red = [k for k, v in base.items() if not v]
    print(f"baseline: {len(base) - len(red)}/{len(base)} checks green")
    for k in red:
        print("  ALREADY RED:", k)
    if red:
        return 1
    print()

    survivors = 0
    for name, (_, expected) in MUTATIONS.items():
        result = subprocess.run([sys.executable, __file__, name],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print(f"✗ without {name}: child failed\n{result.stderr[-800:]}")
            survivors += 1
            continue
        after = json.loads(result.stdout)
        still_green = []
        for want in expected:
            hits = [k for k in after if want in k]
            if not hits:
                still_green.append(f"{want}  (NO SUCH ASSERTION)")
            elif all(after[k] for k in hits):
                still_green.append(want)
        mark = "✓" if not still_green else "✗"
        print(f"{mark} without {name}: "
              f"{len(expected) - len(still_green)}/{len(expected)} "
              "expected failures observed")
        for k in still_green:
            print(f"    STILL GREEN — assertion does not test this: {k}")
        survivors += len(still_green)

    print()
    print("every new assertion is load-bearing" if not survivors
          else f"{survivors} assertion(s) would pass against the broken code")
    return 1 if survivors else 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        child(sys.argv[1])
    else:
        sys.exit(main())
