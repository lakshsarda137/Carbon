# Approach 2 — writing Google Docs' own clipboard form

The first approach (⌥⇧C) hands every destination one HTML fragment and lets each
importer make of it what it can. Google Docs makes little of it: it paints a
private document model onto a canvas, translates pasted HTML into that model,
and keeps only what the model has a slot for. Fixed positions, tab stops, column
widths in points and the white between rows all fall through, and every Docs
row in `CLAUDE.md`'s facts table is that importer at work.

Approach 2 (⌥⇧D) skips the importer. When Docs itself copies, it puts its own
model on the clipboard as JSON, and it reads that form back **ahead of the HTML**
when both are present. We write that JSON ourselves. Docs takes it as if Docs
had produced it, and layout that HTML cannot express — real tab stops, tables
with fixed widths and no borders, paragraphs in cells, spacing inside cells —
survives.

Nothing about ⌥⇧C changed. The two routes share every decision up to the HTML;
they differ in what is put on the pasteboard, and on the ⌥⇧D route in one extra
analysis stage that only makes sense when the destination can carry its result.

---

## How to invoke it

| key | what Docs gets | what Word / Gmail get |
|---|---|---|
| **⌥⇧C** | the HTML, as always | HTML / RTF, as always |
| **⌥⇧D** | **Docs' own form** (`org.chromium.web-custom-data`) | HTML / RTF — identical to ⌥⇧C |

```bash
./switchd                            # ⌥⇧C document, ⌥⇧D Google Docs, ⌥⇧S spreadsheet, ⌥⇧W WhatsApp
python3 -m switch --once --profile docs
```

The daemon logs `rich +docs form (551KB)` for a ⌥⇧D capture, and
`Docs form not offered: …` when it fell back to the HTML (see *When it steps
aside*). The menu-bar history replays whichever form a copy was made with.
**Restart the daemon** after any change; it does not reload.

Only Chrome carries the payload (it is Chrome's custom-data pasteboard type), so
Docs in Safari gets the HTML.

---

## The path, end to end

```
capture ──► locate ──► lines (pieces) ──► analyse ──► blocks ──► HTML ──► pasteboard
                                    │                              │
                          docs: columns.py first             docs: gdocs.py
                          (side-by-side stacks               (HTML → Docs JSON,
                           laid out by measured               written beside the
                           columns, then analyse)             HTML/RTF/plain)
```

1. **`switch/pipeline.py`** — profile `docs` runs `columns.analyse_columns`
   instead of `structure.analyse`. Drawn boxes count only as *containers*
   (`_containers`): one with a sibling beside it (a strip of KPI cards) or
   spanning the selection (a callout); a lone box beside text is a column of
   that text (the I-20's F-1). A box whose whole content is one columns table
   is that table with the box's border on its outer edges — never a table in a
   cell. Everything else — locating, tables, lists, integrity check — is the
   shared path.
2. **`switch/emit.py`** — renders the blocks to the same HTML ⌥⇧C makes. A
   column region is a `Table` with `method="columns"`: borderless, first cell
   padded to the margin, its own left indent, the wrap test inside its cells
   judged against the corridor rather than the cell's own widest line.
3. **`switch/gdocs.py`** — translates that HTML into Docs' JSON, checks that the
   characters it carries are the HTML's in order (SR-1), and packs it as
   Chrome's custom-data pickle. `Rendered.docs` holds the bytes; `clipboard.write`
   declares the extra type; `history.Entry.docs` keeps it for replays.

The translator reads the **HTML**, not the blocks, on purpose: every decision
about alignment, indent, list depth, stop rows and cell widths is already in the
HTML, so the two routes cannot disagree about *what* was decided — only about
how faithfully the destination lays it out. That is also why ⌥⇧D can never say
something ⌥⇧C does not.

---

## The Docs format, as measured

Undocumented; every fact below was learned by copying something in Docs and
reading the pasteboard, or from a "Can't sync your changes" banner. If Google
changes it, Docs falls back to the HTML beside it — the payload is ignored, not
misread.

**Envelope.** `org.chromium.web-custom-data` is a Pickle: `u32 size`, `u32
count`, then UTF-16LE `key, value` pairs each prefixed by their length and
padded to 4 bytes. One key: `application/x-vnd.google-docs-document-slice-clip+wrapped`,
whose value is `{"data": "<json>", "dct": "kix"}`. Everything else Docs writes
in the envelope (`dih`, `edi`, `edrk`, `cses`, `sm`, `si`) can be dropped.

**The model** (`data.resolved`):
- `dsl_spacers` — the whole text as one string. Control characters carry
  structure: `\x10` table start, `\x12` row, `\x1c` cell, `\x11` table end,
  `\n` paragraph end, `\x0b` line break inside a paragraph, `-` with a
  `horizontal_rule` slot for a rule.
- `dsl_styleslices` — one array **per character offset** for each style kind.
  Paragraph, list, cell, row and table styles sit on the character that ends
  the thing (`\n`, `\x1c`, `\x12`, `\x10`); text style sits on the first
  character of each run and holds until the next. Get an offset wrong and Docs
  paints the paste, then the server refuses it.
- `dsl_entitymap` / `dsl_entitytypemap` — list definitions (`le_nb.nl_0…nl_8`
  per level: glyph type 9 bullet, 10 decimal, 13 lower alpha, 15 lower roman;
  upper forms 12/14 are a guess), keyed by `ls_id` on the paragraph's list slot.

**Slots we write** (`switch/gdocs_template.json` holds the defaults, copied
from a real Docs copy):
- Text `ts_*`: bold, italic, size (points, fractional fine), family (Docs must
  know the name — matched without spaces, `monospace` → Courier New), colour,
  background, underline, strike, `ts_va` sup/sub, `ts_sc` small caps.
- Paragraph `ps_*`: `ps_al` 0/1/2/3, `ps_il` left indent, **`ps_ifl` the first
  line's absolute position, not an offset** (a plain 1in indent is `il = ifl =
  72`; written as 0 it puts every one-line indented paragraph on the margin),
  `ps_sb`/`ps_sa` space before/after, `ps_ls` line spacing, `ps_ts` tab stops
  (`tbs_al` 0/1/2 left/centre/right, `tbs_of` points from the margin), `ps_bt`
  a top border (how a section rule between two blocks is drawn — no extra line
  of white).
- Table `tbls_cols`: `col_wt` **0** with `col_wv` in points is a fixed width
  (`2` is stored and never laid out); `tbls_in` indent; `tbls_bw` border.
- Links: a slice of their own, `{"lnks_link": {"lnk_type": 0, "ulnk_url":
  "…"}}` on the first linked character and `{"lnks_link": null}` after the
  last (copied out of Docs 2026-08-16; a real ⌘C needs Chrome frontmost).
- Cell: padding `cell_pt/pb/pl/pr`, borders per side (`cell_bl…`, each with
  its `_i` flag set **false** or Docs draws the table's border instead — six
  bordered cards arrived frameless), `cell_bgc2`, and
  **`cell_cs`/`cell_rs` on a spanning cell with every covered cell still
  present** — empty, both spans 0. Leave the covered cells out and the spanning
  cell draws short.
- Rules: a table must have a paragraph **on both sides**; every `\n` needs a
  paragraph slot; every row the declared number of cells.

**What the format cannot carry:** images. An image entity names a resource
Google hosts (`i_src`/`i_cid`); a data URI, a placeholder id plus a PNG on the
pasteboard, and a public https URL were all refused with "problem with the file
itself". Pictures do not travel in this form.

---

## The one new stage: laying a region out by its columns

`switch/columns.py`. Two things sit side by side on a page for two reasons, and
the pipeline had one form for both: *pairs* set to a tab stop, because a tab
stop was all an HTML paste could carry. Right for a résumé's employer and
location; wrong for a syllabus whose right column is a stack of its own (TAs, a
two-line OFFICE HOURS, a bullet, a two-line DROP-IN STUDY) — a stack's second
line has nothing beside it, ends the run of pairs, and lands at the left margin.
The I-20 does it with three columns.

Docs' form can carry a borderless table with fixed widths and paragraphs in
cells, which is how a person lays two stacks out in Docs. So on this route:

1. **Rows.** Pieces (lines already split at wide gaps) grouped by vertical
   overlap, each row seeded by its first piece and judged against the taller of
   the two — a display glyph (the I-20's 60pt "F-1") would otherwise swallow
   every row it touches.
2. **Corridors.** For a row with more than one piece, the white between pieces.
   A band grows downward while some corridor stays open; it closes at a row
   that crosses every corridor, at a drawn rule across the region, at a gap of
   more than a line and a half, or at a row that begins left of everything in
   the region so far (the bullet under the syllabus's weights block). It grows
   *upward* over rows that fit inside one column and touch it ("INSTRUCTOR:
   Jane Harper" above "EMAIL: … | TAs:").
3. **Stack or pairs.** A band is columns only on evidence the pairs form cannot
   use: a row with text on the right side only, or a line that **continues the
   line above it inside a left-aligned column** — the line above ran to the
   column boundary, its next word would not have fitted, *and the style is the
   same*. A value set under its label changes weight and colour (the arrival
   card's MALE under "Sex as indicated in passport") and is a new entry, not a
   wrap. Everything else stays pairs — the résumé's dates depend on that.
4. **Refusals.** A column that is only list markers (a hanging "ii." beside its
   item); an equation (a third of the pieces single glyphs or private-use
   brackets); a line repeating the line above it character for character (a
   repeated value, not its overflow — the invoice's two "June 11, 2026"); and
   any region whose widest **word**, plus Docs' 5pt of padding on each interior
   cell edge, would not fit its column at the table's real width — a 1366pt
   statement's label column gets 41pt and every word wraps, so it keeps the
   tab-stop rows the destination re-flows.
5. **Emit.** One `Table(method="columns")`, one row, one cell per column, each
   cell in reading order and a document of its own (`_cell_html` →
   `build_paragraphs`), boundaries at corridor midpoints, a narrow column
   widened by what its widest word and the padding need (`_fit_padding`), the
   table sized in **points** — the type does not shrink with the page, so a
   region 132pt wide needs 132pt, whatever share of the page it was — capped at
   the body less its indent. Rules are restored once, over the whole result,
   since a band's own pass cannot see a rule between itself and a neighbour.

Row alignment across cells is not enforced; the paragraphs' measured excess
spacing (`_extra_space`, which Docs honours inside cells) carries it where the
page has it.

---

## When it steps aside

- **Pictures ≥ 25% of the selection's extent** (`PICTURE_SHARE_FOR_HTML`): the
  Docs form is not offered and Docs reads the HTML, which carries them as data
  URIs. A logo loses to the layout, counted in the log.
- **Character check fails**: the translator's text is compared to the HTML's
  visible text, folded, in order; a mismatch drops the payload, never the
  capture.
- **Any exception** in the translator: same.

---

## Failures met on the way, and what each taught

| symptom | cause | rule |
|---|---|---|
| Paste paints, then "Can't sync your changes"; document breaks | style arrays not aligned to the text after an edit; a table first or last in the payload | offsets are the contract; a table needs a paragraph on both sides |
| Every indented one-liner on the margin, payload says 253pt | `ps_ifl` is absolute, written as 0 | copy the thing from Docs and read what *it* writes before guessing a field |
| Column widths stored (Table options shows 1.02in) but drawn equal | `col_wt: 2` | resize a column by hand, copy, diff against ours |
| Merged header cell drawn short | covered cells omitted | Docs keeps the covered cells, spans 0 |
| Wrapped OFFICE HOURS line at the left margin | pairs form for a stack | the column stage above |
| Arrival card pairs drift apart | "value under label" read as a wrap | a wrap continues in the same style |
| "Letter grades" bullet pulled into the block above | band grew past an outdented row | a row left of the region ends it |
| Grade scale fused into one paragraph per column | wrap judged against the cell's own widest line | judge against the corridor |
| Bank statement header in 41pt columns, every word wrapped | width shares scale, type does not | refuse when a word will not fit |
| `F [0, 60)` and `. For` missing; grade scale four columns | drag route's `confine_to_column` took two row-tails for a column | dropped side must be a column, not the tails of rows |
| Top of the I-20's left column missing (5417 of 7257) | a stale zero-length drag believed because it named 75% of the report | a report >15% larger than the drag disbelieves the drag |
| Run-in headings fused into the paragraph above | grouping never looked at the vertical gap | a wrapped line never sits a blank line below its predecessor (against the block's own pitch, plus half a line absolute) |
| "CONTINUED ATTENDANCE" small and raised | read as a script riding on a lone 10pt space | a script needs text to ride on |
| Syllabus in Times, I-20 values in Arial | NimbusSanL flagged serif; `CourierNew` matched with a space | sans override by name; match names without spaces |
| Grade-12 p5 as loose lines on both routes | Word starts each column divider 5.3pt below the row rule; lattice wanted 2pt | bound the undrawn stretch by 1.5 cell margins (`BRIDGE_INSET`) |
| Invoice dates wrapped word by word; widest résumé date on two lines | identical lines read as a wrap; a table given 24% of the body; a date filling its column read as a left stop | repeated line = repeated value; layout tables in points; alignment per column |
| CXO brief: cards as rows off the margin, callout heading adrift, badges unshaded and frameless, nested table doubling the payload's text | edge-drawn boxes unseen; band growth; tinted fills under `NEAR_WHITE`; cell `_i` flags; a table in a cell | `_edge_drawn_boxes`, bounded growth, `NEAR_WHITE_TINTED`, `_i = false`, box border hoisted onto the table |

---

## Working methodology (how this was built, and how to keep working on it)

- **Learn the format from Docs, never from memory.** Make the thing in a fresh
  Doc (a merged cell, a rule, an indented paragraph, a resized column), select
  all, ⌘C, dump `org.chromium.web-custom-data`, and diff against what we write.
  Ten minutes per fact; guessing cost an afternoon each time.
- **Fresh document per paste.** `docs.new` every time; the first paste after
  navigating is lost — republish, click once, ⌘V again. Something on this
  machine restores the previous clipboard after ~30 s.
- **Read the log line before any theory.** `recovered of reported` and the
  `layers:` list say whether characters were lost at capture, and on which
  rung. Two of the three "the paste is wrong" reports in this work were the
  drag route, not the layout.
- **Look at the source page beside the paste**, rendered, before deciding
  anything is right. Every "saved" I reported without doing that was wrong.
- **Blast radius, classified.** A grouping change is measured over the corpus
  (`tests/regression.py`'s `Downloads` sample) old-vs-new; count changed pages,
  then read the *changed lines* — a split at a sentence end above 10pt of white
  is fine, a split mid-sentence in a maths sheet is not, and the count alone
  cannot tell them apart. The lattice change was measured over 7,343 ruled
  pages the same way.
- **Every gate firing is listed and read.** After each change to `columns.py`
  the script prints every region that became columns, with its cells' first
  words; that list is what caught the constitution's `ii.` and the exam's
  matrices.
- **Each assertion is run with the mechanism switched off** (monkeypatch the
  function or constant) and watched to fail before it is kept.
- **Physical quantities over fractions**: Word's 0.08in cell margin, the
  468pt body, half a line of white. Fractions flapped at the threshold twice.
- **Docs is not the only reader.** Word and Gmail still get the ⌥⇧C HTML/RTF
  from a ⌥⇧D copy, so the routes share the HTML and differ only afterwards.

---

## Open

- Pictures in the Docs form (platform wall; see above).
- Row alignment across the cells of a column region rests on measured spacing;
  a stack that is shorter than its neighbour ends higher.
- The last column of a columns table judges wraps against its own widest line
  ("Springfield, Illinois 62704" fuses with "United States" under it); judging
  it against the page margin split every narrower last column, so it stands.
- Not measured over the corpus in Docs itself — the pages of `test_cases/`,
  the invoice, the brief and the arrival card were pasted and looked at.
- Payloads run 200KB–1MB because the style arrays are per character.
