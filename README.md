# Switch — selection fidelity capture

Copy from a PDF and paste into Google Docs or Word with the formatting intact.

## Run it

```bash
cd ~/Desktop/Switch
pip3 install -r requirements.txt
./switchd                            # foreground, shows a log
./switchd &                          # background
```

Then select in Preview and press one of:

| key | for | shape |
|---|---|---|
| **⌥⇧C** | a document — Google Docs, Word, Gmail | headings, lists, tables, section rules |
| **⌥⇧D** | Google Docs, natively | the ⌥⇧C copy plus Docs' own clipboard form beside it: real tab stops, column widths in points, row spacing. Docs reads that form instead of the HTML; Word and Gmail still get the ⌥⇧C copy |
| **⌥⇧S** | a spreadsheet — Sheets, Excel | one row per line, cells split on tab stops, no blank rows |
| **⌥⇧W** | a chat window — WhatsApp | plain text, `*bold*`, and tables padded into columns |

Then paste with **⌘V**.

The three profiles say exactly the same thing; only the shape differs. A sheet has
nowhere to draw a section rule or a bullet, and the document form's blank line
between blocks leaves every other row of a sheet empty.

A *Tink* means a rich capture. A *Pop* means plain text only. A *Basso* means
nothing was captured. Every capture is also logged to `~/Library/Logs/switch.log`.

### Pasting into WhatsApp

A chat window has no typeface, no colour, no indent and no table. What it does
have is a face where every character takes the same width, which WhatsApp will
switch on for any text wrapped in three backticks — so a table can be rebuilt
out of spaces and pipes and it lines up exactly:

```
S.No | Subject Name              | Grade
-----+---------------------------+------
   1 | English Language          | A*
   2 | Hindi                     | A*
```

Bold and italic become WhatsApp's own `*x*` and `_x_`. Underline, colour and
typeface do not exist there and are dropped. A table with more columns than can be given
workable room is rewritten as one small stack per row rather than squeezed until
it wraps. **Only plain text is put on the clipboard** — offering a rich form beside
it would invite the destination to use that instead and throw all of this away.

Where the page draws a table's rules, they are drawn; where the columns are
held apart by white space alone, so are these — a pipe is a rule, and putting
one where the document draws none invents structure it does not have.

A column too verbose for the width **wraps inside its column** rather than
costing the table its shape, and a cell keeps the line breaks the page drew in
it — so a schedule with two days per cell arrives with those two days on their
own lines, under each other, as on the page.

Measured 2026-08-13 by sending a ruler inside such a block: WhatsApp on a Mac
wraps after **90 characters**, so the default is 88. That is the bubble's
maximum and it scales with the window, so a much narrower window wants a lower
value:

```bash
SWITCH_MESSAGE_WIDTH=70 ./switchd
```

Being under costs a table some height. Being over costs it its alignment, which
is the only thing the block is for.

This is a WhatsApp feature specifically: iMessage has no same-width face, so
columns there will not line up.

### The last few copies

macOS keeps no clipboard history, so the copy before this one is gone — and here
that costs a walk back to the document and another second of work. The menu bar
item keeps the **15 most recent** captures (`--history N`, or `SWITCH_HISTORY`;
0 turns it off). Pick one — the first nine answer to a bare digit while the menu
is open — and press **⌘V**. A menu hands key focus back to whatever was in front,
so the caret is still where you left it.

What is stored is the finished copy, not the document: the same three things the
pasteboard was given, so a replay is byte-identical to the paste it repeats. It
lives in memory and dies with the daemon, and only captures you asked for go into
it — nothing watches the clipboard (NG3).

Add `--allow-inference` only when you want a model consulted about regions the
geometry cannot decide. It is off by default and nothing leaves the machine
without it — and it is not free: measured 2026-08-10, two calls on one page cost
**12.1 seconds**, and both were correctly rejected for scoring under the 0.90
bar. The deterministic path handles more than it used to.

### The app and menu bar

Switch opens as a native macOS app with Home, Copies, Formats, and Settings.
Home shows the two newest successful captures; Copies shows the complete current
session with search and Document/Spreadsheet filters. History is kept only in
memory, newest first, and is capped at 50 entries. **Clear history** removes it
immediately, and quitting Switch removes it automatically. History rows contain
only a short excerpt and capture metadata—they do not retain HTML, RTF, images,
source paths, or a replayable clipboard payload.

The floating status control and menu bar icon show which of five things the
background service is doing:

| icon | means |
|---|---|
| 🗎 document on a clipboard | running, waiting for the hotkey |
| ⋯ in a circle | capturing right now |
| ✓ in a circle | that one came back with its formatting — clears after a second |
| ! in a circle | that one came back as plain text, empty, or failed. Stays until the next capture replaces it |
| ⚠ in a triangle | the hotkeys are doing nothing, because Accessibility has not been granted |

Open the menu for what the last capture actually did — the document, how much came
back, whether it was rich, how long it took — which is the log's own line
without the log. It also holds **Open Log**, **Quit Switch**, and, when the
permission is missing, **Grant Accessibility…**, which opens the right pane of
System Settings.

`--no-menu-bar` runs without it.

The permission is worth one note. Granting it to a **running** daemon does not
take effect: macOS reads the grant when a process first connects, so Switch has
to be restarted afterwards. The menu says so rather than claiming to be ready,
and offers **Restart Switch** when it is running as a bundle.

### As an app bundle

```bash
python3 package.py                      # builds ~/Applications/Switch.app
python3 package.py --universal          # keep Intel too, roughly +20MB
python3 package.py --prefix build --no-register --dmg
                                        # builds build/Switch.app + Switch.dmg
open -a ~/Applications/Switch.app
```

The Accessibility grant attaches to `Switch.app` instead of to whichever
terminal happened to launch the daemon, which is the main reason to build it.

The bundle is **self-contained** — about 52MB, holding its own interpreter, a
trimmed standard library and every package the daemon imports, so it runs on a
machine that has never had Python or PyMuPDF installed. Of that, 23MB is
MuPDF's own static library and is the floor for anything built this way.

**Handing it to a tester** (ad-hoc signature, so Gatekeeper refuses a
downloaded copy until the quarantine flag is cleared; a Developer ID and
`notarytool` would remove that step, and would keep the Accessibility grant
across rebuilds):

```bash
python3 package.py --universal --prefix ./build
hdiutil create -volname Switch -srcfolder ./build/Switch.app -ov -format UDZO Switch.dmg
```

On the other Mac: drag `Switch.app` to `/Applications`, then
`xattr -dr com.apple.quarantine /Applications/Switch.app`, open it, grant
Accessibility (System Settings → Privacy & Security), quit and reopen. To
update: quit the running copy (`pkill -f Switch.app`), delete the app, remove
its Accessibility entry (every build is signed differently), then install again.

### Test the DMG on another Mac

The DMG is for a controlled test on a Mac whose user trusts the person who built
it. The default build is Apple Silicon-only; use `--universal` only when the
Python runtime and every native dependency used for the build actually contain
both `arm64` and `x86_64` slices.

1. Send `build/Switch.dmg` to the test Mac and open it.
2. Drag `Switch.app` onto the Applications shortcut.
3. Because this build is ad-hoc signed and not notarized, macOS may block the
   first launch. Control-click `/Applications/Switch.app`, choose **Open**, and
   confirm only if the tester trusts the build. If that override is unavailable,
   a controlled tester can remove the quarantine attribute explicitly:

   ```bash
   xattr -dr com.apple.quarantine /Applications/Switch.app
   ```

   Do not use that command for a DMG from an untrusted source. Public or wider
   beta distribution should use Developer ID signing and Apple notarization
   instead.
4. Start the app, then enable **Switch** in System Settings → Privacy & Security
   → Accessibility. Quit and reopen it after granting permission; the permission
   is read only at startup.
5. Open a text-based PDF in Preview, select text, press **⌥⇧C**, and paste into
   Google Docs or Word. Check `~/Library/Logs/switch.log` if no sound plays or the
   result is plain text.

`Switch.app` has a normal Dock presence and native window. Its bundled Python
worker remains a background component; it communicates bounded copy summaries
to the window over a private child-process pipe. The menu bar status remains
available whether or not Accessibility permission was granted, so a launch that
cannot capture yet still has somewhere to explain the required setup.

### Permission

Accessibility permission attaches to the **application that launches the
process**: from a terminal, grant it to Terminal (or iTerm); the bundle, to
`Switch.app`. One does not cover the other.

Two things will make a grant that looks correct fail anyway, both of which
`package.py` now handles:

- The bundle must be **signed**, even ad-hoc, and sit where Launch Services
  scans (`~/Applications`); a build directory elsewhere is ignored.
- Nothing may modify the bundle after signing. Python writing `__pycache__`
  into it breaks the code seal, and macOS will not honour a TCC grant for a
  broken seal — a permission granted, shown as granted, asked for again on
  every launch. The launcher sets `PYTHONDONTWRITEBYTECODE`.

Ad-hoc signed, so a rebuild invalidates the grant; re-grant after `package.py`.

## What it actually does

Normal ⌘C from Preview loses formatting for a reason: the system's PDF text layer
reports every typeface as Helvetica before any application sees it. Preview's own
clipboard HTML therefore contains **zero bold, zero italic, no real font names and
no tables**, with every visual line as its own paragraph.

So this ignores that layer. On ⌥⇧C it:

1. works out **which part of the document you pointed at**. When the selection
   was made with the mouse that is a measurement, not a search: the daemon's
   event tap already sees the drag, each page reports its own rectangle on
   screen, and the two give the drag's endpoints in the page's own coordinates —
   so the file is read directly and nothing is matched at all. It also reads the
   **source file path** from the window, picking the window that actually holds
   a selection, since the one the app calls "focused" is often a different open
   document. Keyboard and ⌘A selections have no drag, and those fall back to
   locating the reported text in the file, trying four strategies in order of
   confidence and warning when only a weak one succeeded;
2. reopens that PDF and reads the real embedded font resources, recovering
   typeface, weight, slant, size, colour and underline, with exact glyph
   geometry — and the colour painted *behind* each block, cell and list, so pale
   type lifted off a dark panel stays legible instead of arriving white-on-white.
   That backdrop is read off a render of the page rather than off the file's own
   claim, because blend modes and soft masks routinely draw a fill in a colour
   the content stream never mentions;
3. rebuilds structure from that geometry — reading order, paragraph reflow,
   headings, tables, lists and the rules drawn between sections. Spacing is part
   of that: the white a document leaves between its groups is measured and
   reproduced as the excess over that document's own usual gap, and so is line
   spacing, because neither survives otherwise and a form without them arrives
   as one grey slab. Emphasis is read the same way — relative: a card setting
   its labels in Roboto-Regular and its answers in Roboto-Medium has no bold bit
   set anywhere and no "Bold" in any font name, yet every reader sees the
   answers as emphasised, so a face heavier than its own family's dominant
   weight on that page is bold. Tables are read
   from whatever the document draws its grid in: stroked rules, or the
   alternating filled bands that nearly every table designed in the last decade
   uses instead. A grid is recognised from the extent its own boundaries agree
   on, so one drawn under a section rule or inside a box is still a grid, and
   several set side by side stay separate. Word draws a table's border a cell
   at a time, so a row boundary arrives in pieces with a break wherever a
   column divider crosses it, and a divider frequently falls in the middle of
   what the extractor reports as one run — both are settled against the ink the
   document draws. Lists include bullets no application can report — some exist
   only as vector art, some are private-use codepoints that mean "bullet" only
   to a font left behind in the file, and some are real characters a word
   processor stores *after* the text they introduce, so a selection ending on a
   list item stops just short of that item's own bullet. Numbered lists stay
   numbered;
4. writes HTML, RTF and plain text to the clipboard at once, so each destination
   takes the richest form it understands.

There are two destination profiles rather than one per application, because
Google Docs, Word and Gmail all want the same thing and already take different
representations from the same single copy. Document versus spreadsheet is the
split where the right answer genuinely differs.

Typical capture takes 20–60 ms. A selection the application reports in an order
the file does not use costs more, because pages have to be re-ordered to find it:
about 800 ms worst observed, on a fourteen-page formula sheet. Only pages whose
raw text plausibly holds the selection are ever ordered — reading a page's text
costs a millisecond, ordering it costs a hundred — and each page-level parse is
made once per document rather than once per reader, which is worth 200 ms on a
page dense enough to need it.

## The guarantee

Every character in the output is traceable to a captured run. Before anything
reaches the clipboard, **both** the rich result and the plain one are compared
against the captured text as a character multiset — nothing may be dropped,
duplicated or invented. If either check fails, the rich result is discarded and
plain text is published instead.

The two exceptions are enumerated rather than tolerated. A marker the list markup
draws itself is removed from the text and added back into the comparison; a
marker the plain form has to spell out is counted the other way.

Structure that carries no characters — a section rule, a recovered bullet, the
fill behind a block of text — is outside that comparison by construction, not by
exemption. It is drawn by the markup, so there is nothing for it to add.

The spreadsheet form is covered by the same check unchanged: it reshapes blocks
into rows of cells and never rewords them, and the comparison discards
whitespace, which is all that differs. The suite asserts the two profiles'
character multisets are equal.

Verified on 2026-08-07 across 236 pages of 160 assorted PDFs — zero integrity
failures, zero errors, mean 58 ms per page and 437 ms at worst, and no page
gaining a table it does not have.

## Test suite

```bash
python3 tests/regression.py     # every past failure, through the real path
python3 tests/render.py         # the paste laid out in Chrome at three widths, measured
python3 tests/sweep.py          # 236 pages: integrity, cost, fabricated tables
python3 tests/publish.py        # the daemon's publish path: RTF, real pasteboard
open "$(python3 tests/preview.py)"   # source page vs paste, side by side
```

Every bug that has shipped is a case in `regression.py`, and each one runs
through `process()` — the same entry point the daemon uses. That matters: every
regression so far came from verifying one stage in isolation and assuming the
whole path behaved the same way. It does not.

Cases capture *part* of a page as well as all of it, and reconstruct the
selection in the order the file stores runs rather than the order they read in.
A whole-page capture is the easy case and hides a whole class of failure: it
always contains every bullet, so it never notices that the one at the boundary
of a real selection is missing.

As of 2026-08-10 that is **310 checks across 35 cases**.

`render.py` is the newer half, and it exists because the rest of the suite reads
markup while a user reads a rendering. Those are not the same thing: a style
attribute can be exactly right and the paste still broken. It lays the clipboard
HTML out in headless Chrome at three destination widths and asserts what a
reader would — nothing spills past the edge, and no line the document set as one
line arrives as two. Three widths, not one, because a layout that only works at
the width it was authored for is the bug. On its first run it found a paste
2.7× wider than the body it was going into, on a document the rest of the suite
had been passing for months.

A passing assertion proves nothing on its own, so each one is written and then
run against the code with its own mechanism switched off, to watch it go red.
That discipline is what found a check that was vacuously true on this machine's
corpus, a check whose search was capped at the first 400 files of a 2679-file
corpus and so reported "no such case" rather than looking, and a check for "the
RTF kept its table cells" that was really looking for a tab character anywhere
in the string. Several checks carry a count in their own name — `(3 seen)` —
so a corpus that contains none of the case says so rather than passing quietly.

`tests/mutation.py` automated that across every assertion at once. It is kept
for reference and is no longer run: it took tens of minutes to say what a
five-line throwaway script says about one assertion in seconds.

`preview.py` is the one that matters most when something looks wrong: it puts
the source page beside the exact HTML the clipboard receives. Markup that reads
correctly can still paste badly — see the Google Docs note under Caveats — and
the only way to know is to look at it.

**Google Docs can now be measured directly**, which for a long time it could
not. Write the real clipboard, drive a browser to a *fresh* `docs.new`, paste,
then fetch `https://docs.google.com/document/d/<id>/export?format=html` from
inside the page: the exported stylesheet states every column's width in points,
every cell's padding, and the body width. That loop found a defect no browser
can see — the paste before and after the fix is pixel-identical in Chrome at
every width, and 11.25pt different in Docs. Anything claimed about Docs should
be measured this way or labelled as unverified.

The daemon does **not** reload. Restart it after touching anything in `switch/`,
or the next test measures the old code.

## About the model

Tables whose cells are drawn with visible rules are read straight off the lattice
— no model involved, and no guessing. The model is consulted only for regions
that are aligned but *unruled*, where geometry genuinely cannot distinguish a
table from a multi-column layout, since both are short text in aligned columns
(`gpt-5.6-sol`, override with `OPENAI_VLM_MODEL`).

It is sent **geometry only**: column extents, per-cell word counts, rule
positions. It never sees your text, so it cannot fabricate content — that is
prevented by construction, not by instruction. It returns a classification, and
the table is then built from the captured runs.

The bar to restructure anything is 90% confidence. Below that the region is left
flat and the reason is logged. A missed table is a minor inconvenience; a
fabricated one misrepresents the document. Lower `ACCEPT_CONFIDENCE` in
`switch/structure.py` if you would rather have more tables and more risk.

Budget: at most `SWITCH_VLM_MAX_CALLS` (default 4) requests per capture. Most
pages need none.

## Caveats

- **Scanned/screenshot PDFs won't work.** There is no text layer to read, so
  there is no selection to capture. Known and out of scope.
- **Accessibility is read once, when the process starts.** Granting it to a
  daemon that is already running does nothing — it will report itself trusted,
  every window will return no attributes, and every capture will quietly fall
  back to plain text with "does not expose a source file". Restart it. The same
  applies after editing anything in `switch/`: the daemon does not reload.
- **Fonts you don't have installed** fall back to a matching generic. Google Docs
  has Lato and many others; Word may substitute.
- **Google Docs re-interprets block-level CSS on a container.** It discards block
  borders, ignores page-level fills, and applies a margin declared on a `<table>`
  to the paragraph inside every one of its cells. Everything block-level is
  therefore written on the paragraph rather than on the container.
- **Google Docs charges a pasted table for the cell padding it is told to drop.**
  Measured 2026-08-07 in a 468pt body: cells declaring `padding:0` produce a
  456.75pt table; zeroing only the row's two outer edges produces 466.8pt;
  declaring nothing produces 468pt with the text inset 5pt. Docs honours the zero
  when it *draws* the cell but has already taken the padding out of the width it
  gives the table — so a right-aligned entry, whose right edge is the table's
  right edge, lands short of the margin the body text reaches. Zero is therefore
  declared only on the two edges that claim a position. Nothing about the cells
  moves the total; only the table's own declared width does, and Docs honours
  `max-width` too, so no over-declaration exists that a browser would clamp and
  Docs would not.
- **A Google Docs document can end up painting text it does not contain**, and a
  reload does not clear it. Seen 2026-08-07 on a document that had been pasted
  into and select-all-replaced a dozen times: Docs' own word count and Google's
  exporter both reported one résumé, while the editor drew a whole unrelated
  outline below it, overlapping the last line. A paste into that document looked
  truncated and was not. **The screen is not the document** — check the daemon's
  log line and Tools ▸ Word count before believing a short paste, and start a new
  document rather than trying to repair one in that state.
- **Google Docs reads the CSS spelling of a list's numbering, not the HTML
  attribute.** `<ol type="a">` is ignored outright and every level is numbered
  `1. 2. 3.`; `list-style-type:lower-alpha` is honoured. It does not derive the
  style from the nesting depth either, so both the depth and the numbering have
  to be stated, and both are (2026-08-07, confirmed against Docs itself).
- **Say nothing about where a line sits unless the document said it.** Anything
  left unstated is inherited from wherever the cursor was — which is why weight,
  slant, colour and underline are all written out explicitly, including black,
  which used to be omitted for being the default. Alignment is the exception and
  is deliberately *not* defaulted: `_alignment` stays silent when the page states
  nothing, because a guess about position is a claim about the document, and one
  such guess moved a section rule in Docs on a page where it changed nothing at
  all in a browser.
- **Only apps that expose their source file** get full fidelity — Preview does.
  Anything else (Chrome's PDF viewer, chat apps) still captures correct text, and
  says in the log what was unavailable.
- **Tables are conservative by design.** A grid the document *draws* — in rules
  or in bands — is recovered directly. One that is merely aligned needs the model
  to confirm. Bulleted lists and multi-column layouts are deliberately *not*
  treated as tables. Where a selection stops part-way through a table and takes
  no cell from the second column, it is emitted flat rather than as a
  one-column grid; the row shading still travels.
- **Symbol glyphs are decoded; other private-use faces are not.** A Symbol-font
  glyph reaches any extractor as `U+F0xx`, an empty box outside the font. Adobe
  publishes the Symbol encoding, so `0xB4` *is* `×` and it is written as `×` —
  recovering what the document says rather than guessing at it. Wingdings, a
  barcode face and a TeX math font have no such table, so those pass through
  unchanged and the log says how many will paste as boxes. A glyph opening a
  line is a bullet either way, and the list markup redraws it.
- **Selection order is not assumed, and neither is completeness.** An application
  reports its selection in whatever order it reads the page — Preview reads a
  rotated page column-major, every label first and then every value — and on a
  formula it silently omits glyphs it could not order, so its text is a *subset*
  of the document, not just a permutation of it. **A drag sidesteps all of that**
  — it is measured, so there is nothing to agree about. Where there is no usable
  drag, four strategies are tried in order of confidence: the app's own page
  split, exact matching across several orderings, an approximate match of the
  whole selection keeping the best page, and finally identification by content.
  The last two warn that the boundaries are approximate, and drop anything in
  the range the application shows no trace of — a contiguous range through a
  two-column page otherwise brings the column beside it along.
- **Mathematics is only partly handled.** Sub- and superscripts are recovered,
  and Symbol operators are decoded. **Fractions, radicals and tall brackets are
  not**: a fraction's numerator, its drawn bar and its denominator are three
  separate things to the geometry, and `√` is usually vector art with no
  character behind it at all — Preview cannot even select it. A dense formula
  sheet will paste as legible, correctly-typeset fragments in roughly the right
  order, not as the equations it shows. See `CLAUDE.md` for why more layout
  rules are the wrong fix for this.
- **Rotated (landscape) pages are handled.** MuPDF reports text and vector
  drawings in the page's unrotated space, where a line of text runs vertically;
  both are normalised into displayed space before anything reads them. About 9%
  of pages in a real corpus are rotated, and without this they silently produce
  transposed structure.
- **Section rules are emitted as `<hr>`.** That is the one element every
  destination maps onto a horizontal line; block-level CSS borders are discarded
  by Google Docs on paste. A rule is only reproduced when it falls in the gap
  between two blocks, which is what excludes a table's own lattice and an
  underline within a paragraph. Across the sample above, 44 of 107 pages have
  none, and no page ever produces more rules than the file actually draws.
- **A ruled grid that is not recognised as a table still shows its rules**, as
  separators between the rows rather than as cells. Closer to the source than
  dropping them, but it is not a table, and it looks busier than one.
- **A merged cell spanning a grid's full width lands in one column**, not
  across all of them. A section header row inside a table therefore arrives
  beside its row rather than over it. Merged cells are an open question
  (`REQUIREMENTS.md` Q1), not something the geometry currently answers.
- **There is no right-click entry, and there cannot be one from Python.** macOS
  routes a Services provider by bundle identity, and the python.org framework
  interpreter always reports its main bundle as `Python.app` / `org.python.python`
  — whatever the executable's path, `PYTHONHOME` or `__CFBundleIdentifier` say.
  `NSPerformService` answers NO and the menu item does nothing. Reaching the
  context menu needs a small compiled helper that is the provider and forwards to
  this daemon; see `CLAUDE.md`.
- **Two blocks set side by side are separated only one level deep.** A page with
  several such structures has only its widest corridor honoured; the rest keep
  baseline order. A remittance stub reads correctly as a selection and still
  interleaves when the whole page is captured.
- **Two columns whose rows happen to line up are read as one block**, and their
  entries interleave. This is the largest open defect: unlike everything else
  here it makes the paste *say something the document does not*. A syllabus
  setting INSTRUCTOR / EMAIL / OFFICE down the left and TAs / OFFICE HOURS down
  the right has both columns' rows at the same heights, which is exactly what a
  résumé's "Rice University …… Houston, TX" looks like — and there the two
  halves really do belong together, so splitting them would be the bug. The
  right column's *wrapped* lines then join whichever label is nearest on the
  left. Nothing measured so far tells the two arrangements apart; `CLAUDE.md`
  records the attempts and why each failed.

  A second approach was built and backed out in August 2026: read the column
  from a left edge that several lines start at, then give each line a cell
  without moving anything. It reads the syllabus correctly and leaves a résumé
  alone — a piece that ends on the right margin is a right-hand stop, not a
  column, which is the whole of that guard. It fails on a **two-column form**:
  an arrival card measures the same by corridor width, row sharing, left-edge
  repetition, height coverage and words per line, and must not become a table,
  because a pasted table takes its vertical layout from its own rows and the
  blank lines the form draws between its groups disappear. Unsolved.
- **A line set in small capitals is not a subscript.** Its dominant point size is
  the small-cap one, which is smaller than the body text beside it, so the rule
  that pulls a raised or lowered fragment back onto the line it belongs to used
  to claim it — and on a two-column page that dragged a label into the *other*
  column's row. A script never both holds a character as large as the line it
  rides on and hangs below that line's foot; a small-capitals label does both.
- **A name is not a list item just because it begins "B."** A timetable's
  "B. M. (HL)" was pasted as list item B with its own first letter removed. An
  ordinal is demoted only on evidence against it: the same ordinal used twice
  with nothing counting, or — inside a table cell, which always arrives whole —
  no sibling at all. A page holding only "2." is question 2 of a list that began
  on the page before, and keeps its numbering.
- **Text centred inside a table cell arrives centred.** A cell is never told how
  wide it will be, so symmetry against its margins cannot be measured; centred
  lines share a midpoint instead, whatever the cell measures around them. Read
  as three separate left indents — which is what a cell used to get — the widest
  of them took 23pt out of a 37pt column and broke "1 hr" over two lines.
- **A numbered section heading is a heading, not a list item**, when its number
  and its words are both set above the page's body size — otherwise "1. Overview"
  would be pasted as a numbered list and take the destination's own indent
  instead of the one the document draws. A numbered list set at body size is
  still a list, and still keeps its own numbers.
- The hotkeys are swallowed, so ⌥⇧C and ⌥⇧S do nothing else while the daemon runs.
- Your existing clipboard is saved and restored if a capture yields nothing.

## Where this is going

**Taking the selection as coordinates is done** (`geometry.py`). A whole family
of failures — wrong order, dropped glyphs, "could not be located", boundaries
off by a few characters — sat in one stage: matching the string Preview reports
against the file. A drag is now measured through each page's own rectangle on
screen instead, and text matching survives only as the fallback for keyboard and
⌘A selections. What that stage cannot do is verify itself: the accessibility
read needs a human hand on the trackpad.

**Fitting a destination that is not the page.** The largest family by volume.
Column positions travel as percentages of whatever width the destination gives
the text, but the type does not shrink with them — a page set 612pt wide pasted
into a ~468pt Google Docs body has every column a third too narrow. Measured
across 94 pages, 424 of 1176 tab-stop cells do not fit. `tests/render.py` lays
the paste out in Chrome at three widths and measures it; it currently fails 4 of
12 corpus pages, which is the honest score.

**Read what the document states, everywhere it states something.** Constants
standing in for measurements — a fixed margin where the page sets its own
spacing, a fixed idea of "bold", no line spacing at all — and, subtler, reading
the *wrong end* of what the page states: every tab stop was measured at its left
edge, so one right-hand stop used six times became six columns. Any remaining
constant in `emit.py` is a candidate.

**Tables are only 4% drawn.** Of 52 tabular-looking regions across 71 pages, 2
had rules or bands and 50 had nothing but alignment. The deterministic path is
exact and covers almost nothing; everything else is left flat by default. A real
column keeps the same left edge row after row, and that is the signal the old
whitespace detector missed.

**Outlines are done.** A nested list is one level deeper than the nearest item
above it with a smaller left edge, measured over the whole page rather than over
the selection — a drag begins where the reader wants it, so the item that owns
the first selected one is routinely just outside, and whether an ancestor
happened to be selected must not decide how deep its child is. Depth carries
across a page break for the same reason. What remains is that the depth is
measured, never read: a tagged PDF states its own outline and PyMuPDF 1.22
exposes no way to link a tag to the text it covers, so the file's own answer is
still unread.

**Mathematics** is the fourth front, and more layout rules are not the answer
there. `CLAUDE.md` has all of these arguments in full.

## Layout

| file | role |
|---|---|
| `capture.py` | Accessibility: selection, source file, page rectangles, the drag, synthetic-copy fallback |
| `geometry.py` | The drag in the document's own coordinates: screen point → page → caret → region |
| `evidence.py` | PDF runs with true fonts and geometry; rules, marks, fills and backdrops, underlines; locating the selection |
| `structure.py` | Reading order, reflow, headings, lists, dividers, drawn-grid detection |
| `glyphs.py` | Characters the file's own text map lost: font tables first, a shape-verified model second |
| `model.py` | `Run`, font analysis and weight, Symbol decoding, the folding used for matching |
| `infer.py` | Geometry-only structural adjudication |
| `emit.py` | HTML/plain rendering, measured spacing and leading, per-region shading, and the integrity checks |
| `clipboard.py` | Multi-representation pasteboard read/write |
| `pipeline.py` | Merges the evidence layers; chooses candidate pages and locates the selection |
| `daemon.py` | Hotkeys, destination profiles, threading, feedback |
| `menubar.py` | The status item: what state the icon shows and what the menu says |

`package.py` builds the app bundle: a compiled launcher, the interpreter copied
in beside it, ad-hoc signed.

Requirements are in `REQUIREMENTS.md`; its `FR-*`/`SR-*`/`C-*` ids are cited from
the code comments. Working notes for whoever picks this up next — including the
facts that cost hours to find and the mistakes that have actually shipped — are
in `CLAUDE.md`.
