"""Structural adjudication for regions geometry cannot settle.

Whether aligned text is a table or a multi-column layout is underdetermined by
the available data (C5), so for those regions -- and only those (FR-25) -- a
model is asked to make the call.

The model is given geometry and nothing else: column extents, per-cell word
counts, rule positions. It never sees the text. That is deliberate. A model that
cannot read the content cannot fabricate it, which makes the content-integrity
guarantee structural rather than a matter of trusting an instruction (FR-22).
Its answer is a classification, not prose (FR-23), and the table is then built
from the captured runs, never from anything the model returned (FR-21).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .config import SETTINGS
from .structure import Candidate, _intervals
from .vlm import chat_json

VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "confidence", "header_rows", "reason"],
    "properties": {
        "kind": {
            "type": "string",
            "enum": ["table", "columns", "list", "unknown"],
            "description": (
                "table: a grid whose cells are related across both axes. "
                "columns: independent parallel text flows sharing a page. "
                "list: a single flow of short aligned entries. "
                "unknown: the geometry does not decide it."
            ),
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "header_rows": {
            "type": "integer",
            "minimum": 0,
            "maximum": 3,
            "description": "Leading rows that label the columns; 0 if none.",
        },
        "reason": {"type": "string", "description": "One short sentence."},
    },
}

INSTRUCTIONS = """\
You classify the layout of a region of a PDF page.

You are given geometry only -- no text. Each cell is described by the horizontal
band it occupies and how many words and characters it holds. You cannot read the
document, and you must not speculate about what it says.

Decide which of these the region is:

- "table": cells are related along both axes. Rows are short and parallel; a cell
  in column 2 belongs with the cell beside it in column 1. Cells are typically
  brief. Empty cells in a column are normal (checkboxes, blanks).
- "columns": two or more independent text flows running down the page side by
  side. Cells are long, of similar length, and the columns fill comparable
  vertical extents. Nothing relates a line in one column to the line beside it.
- "list": essentially one column of entries; the apparent second column is
  incidental.
- "unknown": the evidence does not decide it.

Answer "table" only when the row-wise relationship is positively supported. A
region wrongly called a table misrepresents the document, whereas a table left
flat is a minor inconvenience -- prefer the flat answer when genuinely unsure.
"""


@dataclass
class Verdict:
    kind: str
    confidence: float
    header_rows: int
    reason: str
    disclosed: bool = True


def describe(cand: Candidate, rules=None) -> dict:
    """Reduce a candidate region to geometry, with no text content."""
    x0, y0, x1, y1 = cand.bbox
    bounds = cand.columns

    def column_of(a: float, b: float) -> int:
        mid = (a + b) / 2.0
        return sum(1 for x in bounds if mid > x)

    rows = []
    for i, row in enumerate(cand.rows):
        cells: dict[int, dict] = {}
        for line in row:
            spans = _intervals(line)
            if not spans:
                continue
            ci = column_of(spans[0][0], spans[-1][1])
            slot = cells.setdefault(
                ci,
                {"column": ci, "x": [float("inf"), float("-inf")], "words": 0, "chars": 0},
            )
            slot["x"][0] = min(slot["x"][0], spans[0][0] - x0)
            slot["x"][1] = max(slot["x"][1], spans[-1][1] - x0)
            slot["words"] += len(line.text.split())
            slot["chars"] += len(line.text.strip())
        for slot in cells.values():
            slot["x"] = [round(slot["x"][0]), round(slot["x"][1])]
        rows.append(
            {
                "row": i,
                "y": [
                    round(min(l.bbox[1] for l in row) - y0),
                    round(max(l.bbox[3] for l in row) - y0),
                ],
                "cells": [cells[k] for k in sorted(cells)],
            }
        )

    payload = {
        "region_size": [round(x1 - x0), round(y1 - y0)],
        "column_count": len(bounds) + 1,
        "column_boundaries_x": [round(b - x0) for b in bounds],
        "rows": rows,
    }
    if rules is not None:
        payload["vertical_rules_x"] = [
            round(x - x0) for x, a, b in rules.vertical if min(b, y1) - max(a, y0) > 0
        ][:24]
        payload["horizontal_rules_y"] = [
            round(y - y0) for y, a, b in rules.horizontal if min(b, x1) - max(a, x0) > 0
        ][:24]
    return payload


def adjudicate(cand: Candidate, rules=None, settings=SETTINGS) -> Verdict | None:
    """Ask the model to classify one ambiguous region.

    Returns None when inference is unavailable or the call fails, which leaves
    the region flat -- the safe outcome (FR-17).
    """
    if not settings.can_infer:
        return None

    payload = describe(cand, rules)
    data = chat_json(
        messages=[
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(payload, separators=(",", ":"))},
        ],
        schema=VERDICT_SCHEMA,
        schema_name="layout_verdict",
        max_tokens=4000,
        settings=settings,
    )
    if data is None:
        return None

    header_rows = max(0, min(int(data.get("header_rows", 0)), len(cand.rows) - 1))
    return Verdict(
        kind=str(data.get("kind", "unknown")),
        confidence=float(data.get("confidence", 0.0)),
        header_rows=header_rows,
        reason=str(data.get("reason", ""))[:200],
    )
