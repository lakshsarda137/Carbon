# Selection Fidelity Capture — Requirements

**Status:** draft · **Platform:** macOS (Apple Silicon) · **Last updated:** 2026-08-06

Requirement IDs are stable and append-only. A new requirement takes the next
free number in its section rather than being inserted in sequence, because the
IDs are cited from code comments.

---

## 1. Problem

When a user selects content in any macOS application and copies it, formatting is
silently lost. The user sees bold headings, tables, columns and indentation on
screen; what arrives at the destination is frequently an unstyled character
stream with hard line breaks at the original page width.

The loss is not a single bug. It happens at up to four independent places:

1. **The source format never encoded it.** A PDF is a page-description program.
   It has no paragraphs, headings, lists or tables — only glyphs at coordinates.
2. **The extractor discarded it.** The system's PDF text layer normalises font
   identity, so the distinction between a bold face and a regular one disappears
   before any application sees it.
3. **The source application chose not to serialise it.** Every app decides
   independently which representations to write when copying.
4. **The destination cannot express it.** A chat client has no concept of a table
   regardless of how perfect the extraction was.

The project's purpose is to capture enough information at the moment of
selection that the content can be reconstructed at the highest fidelity the
*destination* can accept.

---

## 2. Goals

- **G1** Capture a user's live selection on demand, from any application.
- **G2** Preserve content **exactly** — no transformation, substitution or
  approximation of the user's text, ever.
- **G3** Recover formatting (emphasis, size, colour, links) and structure
  (paragraphs, tables, columns, reading order) as far as the evidence allows.
- **G4** Re-emit the result in a form the destination understands natively,
  including as a rich clipboard payload.
- **G5** Be explicit about fidelity: every reconstructed attribute must carry its
  provenance, and anything unrecoverable must be reported rather than guessed.

## 3. Non-goals

- **NG1** Editing, storing, syncing or indexing the user's documents.
- **NG2** Round-trip fidelity to the *source file format* (regenerating LaTeX,
  DOCX, etc.). The target is faithful presentation, not source reconstruction.
- **NG3** Background or continuous monitoring of selections. Capture is explicit
  and user-initiated.
- **NG4** OCR of raster-only documents in v1.
- **NG5** Platforms other than macOS.

---

## 4. Users and scenarios

| # | Scenario | Destination | Fidelity expected |
|---|---|---|---|
| S1 | Quote a clause from a contract PDF into a document | Google Docs / Word | emphasis, paragraphs, tables |
| S2 | Copy a form table out of an agreement | Google Docs / Sheets | full grid with cells |
| S3 | Share an excerpt in a chat | WhatsApp / Slack | emphasis + reflowed paragraphs only |
| S4 | Move a styled passage between web apps | Browser | emphasis, links, lists |
| S5 | Archive what was on screen for later review | local record | everything, including pixels |

---

## 5. Platform constraints

These are properties of macOS, not design choices. They bound what any solution
can achieve and must be treated as fixed inputs.

- **C1 — There is no OS-level record of a selection.** Selection state is private
  to each application. The window server knows only windows and pixels. Nothing
  below the application layer can be queried for "what is selected".
- **C2 — Accessibility is a per-application opt-in protocol, not a store.** It is
  a query the application answers. Applications that do not implement it return
  nothing, and there is no lower level to fall back to.
- **C3 — The clipboard is a negotiation, not a document model.** One copy carries
  many representations keyed by type; the source app decides which to offer, and
  data may be promised rather than materialised. Fidelity is bounded by whether
  source and destination happen to share a representation.
- **C4 — Page-description formats carry no semantics.** In PDF, emphasis exists
  only as a distinct embedded font resource, word gaps are kerning offsets rather
  than space characters, and there is no table, list or heading concept unless
  the file was explicitly tagged for accessibility.
- **C5 — Geometry cannot distinguish a table from a multi-column layout.** Both
  present as short text in aligned columns. This is underdetermined by the
  available data, not a gap in any particular algorithm.
- **C6 — Destinations differ enormously in expressive power.** Chat clients
  support emphasis and lists but no tables, sizes or colour. The reconstruction
  target is the destination's expressible subset, not the original.
- **C7 — Privileged capabilities require explicit, revocable user consent**, and
  that consent attaches to the launching application rather than to the tool.
- **C8 — An application reports a selection as a range over its own storage
  order, which is not reading order.** A page-description file may store a run
  anywhere; word processors routinely emit a list marker *after* the text it
  introduces. A drag that ends on such an item therefore excludes that item's own
  marker, even though the user plainly selected the item and can see it
  highlighted around the gap. What the application reports is a faithful answer
  to a different question than "what did the user select".
- **C9 — Emphasis and its unemphasised text are different font resources with
  unrelated names.** The same typeface reaches the extractor as
  `TimesNewRomanPSMT` in roman and `TimesNewRomanPS-BoldMT` in bold. Font
  identity therefore cannot be compared literally, in either direction: names
  that differ may be one family, and the descriptor flags that would settle it
  are frequently wrong (see A2).
- **C10 — A fill's declared colour is not the colour it is drawn in.** Blend
  modes, soft masks, transparency groups, spot inks and overprint all recolour a
  path between the content stream and the page, and none of them are reported
  alongside it — a rectangle declared as opaque pale blue may be drawn as ochre.
  The only description of what a document looks like that is true by definition
  is the rendered page.
- **C11 — Some glyphs have no Unicode identity.** Symbol and Wingdings encode
  their characters in the private use area, where a codepoint means whatever the
  font embedded in that file says and nothing anywhere else. Every bullet in a
  word-processor document arrives this way, as do ticks, arrows and mathematical
  operators set in those faces. A destination without that font draws an empty
  box, and no substitution can be made without changing what the document says.
- **C12 — Emphasis that is not carried by the font is drawn.** An underline is a
  rule under a word, reported independently of the word. It is therefore
  indistinguishable, by geometry alone, from a table's row boundary or a section
  divider that happens to fall in the same place.
- **C13 — A destination re-interprets block-level styling on a container.**
  Google Docs discards a block's borders, ignores a page-level fill, and applies
  a margin declared on a table to the paragraph inside every one of its cells.
  It also *charges the table for padding it is told to drop*: measured
  2026-08-07 in a 468pt body, cells declaring `padding:0` yield a 456.75pt
  table, zeroing only the row's outer edges yields 466.8pt, and declaring
  nothing yields 468pt with the text inset. The zero is honoured when the cell
  is drawn but has already been taken out of the width. What a browser does with
  the markup is therefore not what the destination does with it — the three
  spellings are pixel-identical in a browser at every width — and a container is
  the wrong place to state anything block-level.
- **C14 — Emphasis is a relation between the faces on a page, not a property of
  one face.** A font's descriptor carries a single bold bit that producers
  frequently leave clear, and its name may say Medium, Book or nothing at all.
  Roboto-Medium beside Roboto-Regular is that page's emphasis; Roboto-Medium
  alone is that page's text. No absolute rule over names or flags can separate
  the two.
- **C15 — Vertical space is content-bearing and is carried by nothing else.**
  A form separates its groups with white and by no other means: no rule, no
  heading, no change of face. Reproduced at a fixed spacing the groups cease to
  exist, and the text is still complete.
- **C16 — An application will not give the selection's geometry, but it will
  give the page's.** Preview's `AXPage` exposes neither `AXBoundsForRange` nor
  `AXSelectedTextRange`, so the selected region cannot be asked for directly. It
  does expose `AXFrame` — the page's exact rectangle on screen — which with the
  mouse-down and mouse-up the event tap already sees is a complete mapping from
  the gesture to the document's own coordinates. What the application cannot
  describe, the gesture and the file together can. This is the answer to C8, and
  it applies only to selections made with the mouse: a keyboard or ⌘A selection
  has no gesture to measure and must still be located by its text.
- **C17 — The destination's width is not the source's, and the type does not
  scale with it.** A page set 612pt wide pasted into a ~468pt body has every
  reproduced column a third too narrow at full type size, so any position
  expressed as a share of the width will fail to hold what the document put
  there. Across 94 assorted pages, 424 of 1176 tab-stop cells cannot fit. Which
  end gives — the stop or the line — is therefore a decision the reconstruction
  must make deliberately, not a thing the destination should be left to resolve.

---

## 6. Functional requirements

### 6.1 Capture

- **FR-1** Capture is triggered explicitly by the user via a global hotkey, and
  works regardless of which application is frontmost.
- **FR-2** Capture must gather evidence from every layer available at that
  instant, and record which layers were and were not available.
- **FR-3** Capture must record the exact selected text, byte-for-byte.
- **FR-4** Capture must record available formatting attributes: typeface,
  weight, slant, size, colour, underline, links, alignment and indentation.
- **FR-5** Capture must record on-screen geometry for the selection and, where
  offered, for each run within it.
- **FR-6** Capture must resolve and record the **source document** when the
  application exposes one, since the original file is the highest-fidelity
  evidence available.
- **FR-7** Capture must record a pixel image of the selected region as
  independent ground truth.
- **FR-8** Capture must leave the user's clipboard as it found it. Any
  representation that cannot be restored must be reported, not silently dropped.
- **FR-9** Capture must degrade gracefully: missing layers reduce fidelity but
  never abort the capture.
- **FR-10** A capture must be self-contained and re-processable offline, without
  re-access to the source application.

### 6.2 Reconstruction

- **FR-11** Reconstruction must merge evidence layers, preferring the
  highest-fidelity source available for each individual attribute.
- **FR-12** Every reconstructed attribute must carry provenance identifying which
  layer supplied it.
- **FR-13** Paragraphs must be reflowed — line breaks that exist only because of
  the source page width must not survive into the output.
- **FR-14** Reading order must be recovered from layout, not from the order in
  which content happened to be stored.
- **FR-15** Tables must be reconstructed as real tables, with cells, when the
  evidence supports it.
- **FR-16** Multi-column layouts must be distinguished from tables, and each
  handled appropriately.
- **FR-17** Where structure cannot be determined with confidence, the system must
  emit the flat, unambiguous result and flag the uncertainty. **Omitting
  structure is always preferred to inventing it.**
- **FR-26** Visual structure that carries no characters — a rule drawn between
  sections, the fill painted behind a block of text — must be reproduced where it
  changes how the content reads. Adding no characters, it is outside the content
  check (SR-1) by construction rather than by exemption.
- **FR-27** Reconstruction must not treat what the application happened to report
  as the limit of what was selected. Per **C8**, a marker missing from the
  reported text must be recovered from the source file where the geometry places
  it beside selected text, and supplied by the output's own markup so that no
  character is introduced.
- **FR-28** A backdrop must be resolved for each region of the selection, not
  once for the selection as a whole. A document that paints anything usually
  paints several things, and a single answer applies one region's fill to
  another's text — which does not merely lose formatting but can destroy
  legibility outright, where pale type is moved onto a pale panel.
- **FR-29** Per **C10**, a colour that is reproduced must be the colour the page
  draws, not the colour the file declares, wherever the two can be compared.
- **FR-30** A grid the document draws must be recovered from whichever ink draws
  it. Filled bands delimit rows exactly as visibly as stroked rules, and are how
  a majority of contemporary tables are set.
- **FR-31** Enumeration must be preserved. A marker that names a position in a
  sequence may not be replaced by one that does not, because a renumbered
  document reads as correct and cannot be checked by its reader.
- **FR-32** Per **C11**, a glyph with no Unicode identity must be preserved
  unchanged where it carries content, and the fact that it will not render must
  be reported (SR-2). Where such a glyph is a list marker it may be redrawn by
  the markup under the same terms as any other marker (FR-27).
- **FR-33** Structure recovered inside a table cell must be recovered by the same
  rules as structure outside one. A cell is a document.
- **FR-34** A drawn enclosure is a container. Its content must be laid out as a
  document of its own against the enclosure's margins; lines in different
  enclosures are unrelated whatever geometry they share. The enclosure's border
  is structure the reader sees and must travel (FR-26). An enclosure travels
  only when the selection substantially fills it — selecting content inside a
  box is not selecting the box.
- **FR-35** A tab stop's position is geometry. Pieces of a line arranged to
  stops must land at the document's own stops in the output, expressed in a
  form that scales with the destination's page width — never as literal tab
  characters, which advance to whatever stops the destination defaults to.
- **FR-36** A column divider interrupted by a merged row is still one divider.
  Collinear rule segments must be judged by their summed coverage of a lattice,
  not by the longest unbroken piece.
- **FR-37** Images the selection takes in must travel with it, at their
  displayed position and size, rendered as displayed (masks and colour spaces
  composited). An image carries no characters, so this must not touch the
  content check (SR-1). An image with captured text on it must be excluded,
  or the text arrives twice.
- **FR-38** A character the file's own text map has lost (a ToUnicode entry of
  U+0000) must be recovered from the embedded font's own tables — its cmap,
  its glyph names, an inkless glyph's advance — where those state it. This is
  recovery from a published mapping, under the same doctrine as FR-32's Symbol
  exception, not substitution.
- **FR-40** FR-36 holds on both axes. A rule drawn in pieces, with a break no
  wider than the rule that is drawn through it, is one rule — a table's row
  boundary is drawn a cell at a time and breaks wherever a column divider
  crosses. Equally, pieces that are *not* one rule must not be joined: the
  evidence for joining is the crossing rule, not proximity, or two adjacent
  grids become one and a page border becomes a bridge between unrelated ones.
- **FR-41** A drawn divider bounds text as well as structure. Where an
  extractor reports as one run characters that a drawn rule passes between,
  the run must be cut at the rule, so that no piece is attributed to a column
  the document draws a line against. The cut adds and removes nothing, so it is
  outside the content check (SR-1) by construction.
- **FR-42** A grid must be recognised from the extent its own boundaries agree
  on, not from the first rule that happens to enclose them. A rule wider than
  a grid — a section separator above it, the box it sits in — is drawn on every
  kind of page, and one rule at a time is indistinguishable from a grid whose
  boundaries are all "underlines inside" that wider extent.
- **FR-43** Per **C15**, vertical space between blocks must be reproduced where
  the document uses it structurally — measured against that document's own usual
  gap, so that a page set at one spacing throughout is unchanged and only
  deliberate breaks travel. Space carries no characters, so like a divider it is
  outside the content check (SR-1) by construction.
- **FR-44** Per **C14**, emphasis must be judged relative to the weights the
  page actually sets its text in, not against an absolute list of font names.
- **FR-45** Line spacing must be reproduced where it departs from a
  destination's own default, since nothing else in the output carries it.
- **FR-46** Per **C13**, block-level styling must be written on a paragraph and
  never on a container. Where space belongs above a table or a list, the
  paragraph before it carries it.
- **FR-47** A list's nesting depth is structure and must be reproduced. Depth is
  a property of the *document*, not of the selection: it must be measured over
  the whole page, and across a page boundary where a list continues onto one, so
  that whether an item's ancestors happened to be selected cannot change how deep
  that item is. Only items carrying a marker take part; indented text without one
  is a paragraph and keeps its indent by other means.
- **FR-48** Where a destination derives a list's marker from its depth rather
  than from the enumeration it is given, both must be stated, in every form the
  destination might read. Reproducing depth without reproducing enumeration
  renumbers the document, which **FR-31** forbids.
- **FR-49** Every inherited character property must be stated outright, since a
  pasted fragment takes anything unsaid from its insertion point. This covers
  weight, slant, colour — including the default — and decoration. It does **not**
  extend to position: where the document states no alignment or indent, the
  output must state none, because a default supplied here is a claim about the
  document that was never measured (**SR-1** in spirit; a fabricated position is
  a fabrication like any other).

### 6.3 Output

- **FR-18** Output must be produced in at least: a rich structured form suitable
  for word processors, a constrained form for chat destinations, and a plain
  form as a universal fallback.
- **FR-19** Output must be placeable directly on the clipboard with all
  applicable representations simultaneously, so the destination selects the
  richest one it understands.
- **FR-20** The system must be able to report, for a given capture, what fidelity
  is achievable at a given destination and what will be lost.
- **FR-40** The N most recent published outputs must remain available for
  re-placement on the clipboard, since the platform keeps no history of its own
  and a capture is expensive to repeat. What is retained is the published output
  itself, in the representations already written — never the capture, the source
  document or its text — so a replay is identical to the paste it repeats and
  needs no second reconstruction. Retention is in memory, for the session, and
  covers only user-initiated captures; nothing observes the clipboard (NG3), and
  no document is stored (NG1).

### 6.4 Inference (where deterministic methods are insufficient)

Per **C5**, some structural questions cannot be answered from geometry. Where a
model is used to answer them:

- **FR-21** A model may be consulted **only** for structural and classification
  questions. It must never be the source of user-visible content.
- **FR-22** Model input must not contain legible source text where the question
  does not require reading it, so that fabrication is prevented by construction
  rather than by instruction.
- **FR-23** Model output must be a constrained structural description, not prose
  or transcription.
- **FR-24** Model output must be validated against the exact captured content
  before use, and rejected if inconsistent with it.
- **FR-25** Inference must be gated: invoked only when deterministic evidence is
  genuinely ambiguous, never as the default path.
- **FR-39** As a bounded exception to FR-21/FR-22: a model may be shown the
  rasterised outline of a *single glyph* — no page context, no surrounding
  text — to name a character the file and its fonts cannot (FR-38 exhausted).
  Its answer must be verified against the glyph's own shape and metrics before
  use and rejected on mismatch (FR-24); an unverified answer never ships. Every
  use is disclosed by name in the capture report, and accepted answers are
  cached so each distinct glyph is ever asked about once.

---

## 7. Correctness and safety requirements

- **SR-1 — Content integrity is absolute.** Every character in any output must be
  traceable to the captured content. This is a checkable invariant and must be
  enforced, not merely intended. Source documents may be contracts, medical or
  financial records, where a plausible-looking alteration is a serious failure
  that a reader cannot detect. **Any** output means every representation that
  ships, not only the richest one: the plain form is what most destinations
  actually receive.
- **SR-2 — Silent degradation is prohibited.** Any dropped attribute, skipped
  layer, truncated content or low-confidence inference must appear in the record.
- **SR-3 — Precision over recall for structure.** A missed table is a minor
  inconvenience; a fabricated one misrepresents the document.
- **SR-4 — Captured material is sensitive by default.** Captures may contain
  confidential or personal content. Nothing leaves the machine without explicit
  user consent, and any external call must be disclosed.
- **SR-5 — Least privilege.** Only the permissions actually required are
  requested, each with a stated purpose, and the tool must remain functional at
  reduced fidelity when a permission is withheld.
- **SR-6 — An exception to the content check is enumerated, never tolerated.**
  Where a representation must add or remove a character that the markup supplies
  or spells out for itself, that exact string is recorded and fed back into the
  comparison. Relaxing the check instead removes the guarantee.

---

## 8. Non-functional requirements

- **NFR-1** Capture must complete fast enough to feel instantaneous and must not
  block the user's interaction with the source application.
- **NFR-2** Reconstruction of a single page must complete in well under a second
  on the deterministic path.
- **NFR-3** Where inference is used, its cost must be bounded and reportable, and
  the design must minimise it structurally rather than by prompt tuning.
- **NFR-4** Failures must be actionable: a message must state what went wrong,
  which layer was affected, and what the user can do.
- **NFR-5** Capture records must remain readable and re-processable as the tool
  evolves.
- **NFR-6** An evidence layer that improves fidelity must not be able to cost the
  capture. Where a layer can fail — a page the renderer refuses to rasterise —
  its absence must reduce precision and nothing else.

---

## 9. Acceptance criteria

The project is successful when, without any document-specific configuration:

- **A1** Selecting a passage in a PDF and invoking capture yields output whose
  text is byte-identical to the source selection.
- **A2** Emphasis present in the source is present in the output, verified across
  documents produced by **different toolchains** with different font-naming
  conventions.
- **A3** Paragraphs are reflowed: text wrapped at the source page width arrives
  as continuous paragraphs.
- **A4** A ruled table pastes into a word processor as a native table with the
  correct number of rows and columns and correct cell contents.
- **A5** Multi-column and layout-only regions are **not** reported as tables.
- **A6** The user's clipboard is unchanged after a capture, or the exception is
  reported.
- **A7** Every output attribute can be traced to a named evidence layer.
- **A8** A capture from an application that exposes no formatting still produces
  correct text plus an explicit statement of what was unavailable.
- **A9** Structural inference cost stays within the stated budget across a mixed
  corpus, with the majority of pages requiring none.
- **A10** A selection that begins or ends part-way through a list pastes as a
  list throughout, including the item at the boundary whose marker the
  application did not report.
- **A11** Rules drawn between sections survive the paste, and no rule appears
  where the source has none.
- **A12** A table drawn with filled bands rather than rules pastes as a native
  table, and each row arrives on the colour it is drawn on — including a header
  row whose type is legible only against its own fill.
- **A13** Across a mixed corpus, enabling band recovery adds a table to no page
  that does not have one (SR-3).
- **A14** A numbered list arrives numbered, continuing from the number the
  document uses.
- **A15** A cell containing a list pastes as a list, in the order the cell reads.
- **A16** An underline present in the source is present in the output, and no
  underline appears under a line that merely sits above a table's row boundary.
- **A17** Every representation on the clipboard passes the content check, not
  only the richest one.
- **A18** A ruled table drawn beneath a wider rule, or inside a drawn box,
  pastes as a table — and each of several such tables set side by side keeps
  its own row boundaries.
- **A19** No list marker appears where the document draws none. A border's
  corner fills, a dashed rule's segments and a diagram's small circles are
  ink belonging to what they are drawn on, not bullets.
- **A20** A form whose groups are separated only by white arrives with those
  separations, and a document of uniform spacing arrives unchanged.
- **A21** A value set in a heavier face than its own labels arrives emphasised,
  on a document where no font is named "Bold" and no bold flag is set.
- **A22** Nothing block-level is emitted on a `<table>`, `<ul>` or `<ol>`.

---

## 10. Open questions

- **Q1** How should merged cells (spanning rows or columns) be represented and
  detected?
- **Q2** Should tables spanning page breaks be stitched, and on what evidence?
- **Q3** What is the right interaction for ambiguous structure — silent
  best-effort, or a preview the user confirms before pasting?
- **Q4** Should captures persist by default, given their sensitivity, or be
  ephemeral unless explicitly saved?
- **Q5** How should destinations be detected — chosen by the user, or inferred
  from the frontmost application at paste time?
- **Q6** Is raster-only content (scans, screenshots, remote desktops) in scope
  for a later version, and does that change the content-integrity guarantee?
- **Q7 — settled.** A private-use glyph is decoded only where the mapping is
  *published*, which in practice means Adobe's Symbol encoding and nothing else
  (FR-32). That is recovery, not substitution, so it needs no SR-6 enumeration;
  Wingdings, barcode faces and TeX extensions have no such table and travel
  unchanged and reported.
- **Q8** How should a drawn enclosure be recognised when it is filled rather
  than stroked? `extract_boxes` requires a stroked outline, so a card whose
  border is drawn as four filled rectangles is not seen as a container at all.
- **Q9** Is a one-row drawn grid a table? `MIN_TABLE_ROWS` says no, and the
  unruled path then recovers the same region as a table when it is dragged on
  its own — so the two paths disagree about the same ink.
- **Q10** A paragraph is indented from the selection's left edge; a stop-row
  grid is laid out from that edge. They agree in Google Docs and disagree in a
  browser, so one of the two is placing text where the document does not.
- **Q11** Should a line with content on one side only be admitted to a run of
  stop rows, with the other cells empty? Today it ends the run, which is what
  splits one side-by-side block into several tables and strands the odd row out
  (`Unit 4: Limit theorems`, `25% Exam 2`). Admitting it needs a test that
  excludes the ordinary paragraph — the candidate is "its text opens at an
  *interior* column the run already states, never at the page margin".
- **Q12** Should a column be measured from a piece's left edge or from its first
  inked character? The two differ only where a stored fragment begins with
  whitespace, and the STAT 310 letter-grade table is the case: the page puts
  every `[` at 123.27 / 213.41 / 303.55 / 393.69, but measured from the fragment
  the same brackets read 117.8 / 123.3 / 114.8. Recovering it requires cutting a
  piece rather than re-routing existing ones, which is a change of a different
  risk class (see CLAUDE.md, *Two kinds of change*): unrestricted it would cut
  53.6% of corpus pages, restricted to runs already forming a table, 4.5%.

---

## 11. Glossary

| Term | Meaning |
|---|---|
| **Evidence layer** | An independent source of information about a selection — the application's own description, the clipboard, the source file, or the pixels |
| **Provenance** | The record of which evidence layer supplied a given attribute |
| **Representation** | One typed form of clipboard content; a single copy carries several |
| **Promised data** | Clipboard content not materialised until a receiver asks for it |
| **Reflow** | Removing line breaks that exist only because of the source page width |
| **Ruled table** | A table whose cell boundaries are drawn as visible rules |
| **Banded table** | A table whose rows are drawn as abutting filled rectangles of alternating colour, with no rules at all |
| **Divider** | A rule drawn across the page that belongs to no table — typically the line under a section heading |
| **Mark** | A typographic glyph the text layer does not supply: a bullet drawn as vector art, or one the application failed to report |
| **Backdrop** | The colour painted behind a given region, as rendered rather than as declared |
| **Tagged document** | A file carrying explicit structural markup for accessibility |
| **Stop row** | A single visual line whose pieces are set to tab stops, reproduced as one borderless table row at the document's own column positions |
| **Text weight** | The weight most of a family's characters are set in on a page; anything heavier is that page's emphasis |
| **Measured space** | Vertical white reproduced as the excess over a document's own usual gap between blocks, rather than as a fixed margin |
