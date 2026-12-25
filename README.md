# Carbon

Copy from a PDF on a Mac and paste into Google Docs, Word, a spreadsheet or
WhatsApp, and get back what you saw: the same headings, lists, tables, bold
text and spacing, not a heap of broken lines.

---

## The problem

Everyone has done this. You open a PDF, select a table or a few paragraphs,
copy, and paste into a document. What arrives looks nothing like what you
selected:

- every line of a paragraph becomes its own paragraph, so the text has hard
  breaks in the middle of sentences;
- a table turns into a single column of loose words, with no way to tell which
  number belonged to which row;
- bullets and numbers disappear or become strange symbols;
- bold, italics and the typeface are gone;
- sometimes words come out in the wrong order, or a few characters are
  missing entirely.

People then spend minutes retyping or reformatting something that was already
typed and formatted once. For anyone who works from PDFs all day (students,
researchers, analysts, admin staff) this adds up.

### Why it happens

A PDF is not a document in the way a Word file is. It is closer to a drawing of
a page. It records "put these letters at this spot on the page, in this font"
and "draw a line from here to there". It does **not** record "this is a
paragraph", "this is a list", or "these boxes form a table". Those ideas exist
only in the reader's head, because a person looks at the arrangement and
recognises it.

When you copy from a PDF viewer such as Preview, the viewer hands over only the
letters, roughly in order. Everything your eye used to understand the page is
thrown away. The destination has nothing to rebuild from.

## The solution

Carbon does what a person does when they look at the page: it reads the
arrangement and works out what it means.

When you press Carbon's shortcut instead of the normal copy, it:

1. **Finds exactly what you dragged across.** It uses where your mouse went down
   and came up on the page, rather than trusting the viewer's version of the
   selected text (Preview sometimes reorders or drops characters).
2. **Opens the PDF file itself** and reads every letter in that area along with
   where it sits, how big it is, which font it uses and whether it is bold. It
   also reads the lines and shaded boxes drawn on the page.
3. **Rebuilds the structure** from those measurements, using rules a
   typographer would recognise. Some examples:
   - letters sitting on the same level belong to the same line;
   - a line that stops well short of the right edge ends its paragraph;
   - a grid of drawn lines is a table, and each box in it is a cell;
   - a small dot or dash standing alone to the left of text is a bullet;
   - text is "bold" when it is heavier than the rest of that page, since some
     documents use a medium weight for body text.
4. **Checks its own work.** Before anything reaches the clipboard, Carbon
   confirms that every character it read is present in what it is about to
   paste, with nothing added and nothing lost. If that check fails it falls
   back to plain text and says so. A plain paste is an inconvenience; a paste
   that changes your document's content without telling you would be a real
   harm.
5. **Writes the result in the forms each destination understands**, all at
   once, so pressing ⌘V anywhere picks the best one available.

### Principles it follows

- **Measure, do not assume.** Spacing, indents and line heights are read from
  the page rather than set to fixed values, because every document differs.
- **Never invent content.** Structure can be lost at the edge of a selection
  (half a table may come through as plain rows), but characters are never
  added, removed or changed.
- **Editable over pretty.** The output is always real, editable text. Carbon
  will not paste a picture of the page to make it look right.
- **AI is optional and kept at arm's length.** With `--allow-inference`, a
  model can be asked about a region the rules cannot settle (for example, "is
  this a table?"). It is shown only the shapes of the layout, never the words,
  so it cannot make up content. Its answer is used only when it is at least 90%
  confident. Without that flag, nothing leaves your computer.

---

## Using it

Carbon runs on macOS and works with PDFs open in Preview.

```bash
pip3 install -r requirements.txt
./switchd
```

The first time, macOS will ask you to allow Accessibility access for the
terminal you launched it from. Carbon needs this to see where you dragged.

Then select something in a PDF and press one of these instead of ⌘C:

| shortcut | paste into | what you get |
|---|---|---|
| **⌥⇧C** | Google Docs, Word, Gmail | headings, lists, tables, bold and spacing |
| **⌥⇧D** | Google Docs | the same, plus Docs' own internal format, which keeps exact column widths and alignment |
| **⌥⇧S** | Sheets, Excel | one row per line, one cell per column |
| **⌥⇧W** | WhatsApp | plain text with `*bold*`, and tables lined up in a fixed-width block |

Then paste with ⌘V as usual.

A short sound tells you how it went: a *Tink* means the full formatted copy
worked, a *Pop* means plain text only, a *Basso* means nothing was copied.

Two extras live in the menu bar icon:

- **Recent copies.** macOS remembers only the last thing you copied. Carbon keeps
  the last 15 so you can put an earlier one back.
- **Fix Last Copy.** Opens a page in your browser showing what will be pasted,
  laid out as cards. If Carbon grouped something wrongly, you can drag words
  between paragraphs and table cells, then copy again. The same content check
  runs on the edited version.

To build a normal Mac app you can double-click:

```bash
python3 package.py
```

This writes `~/Applications/Switch.app`, which carries its own copy of Python
and every library.

---

## Project structure

The code follows the path a single copy takes, from your mouse to the
clipboard.

```
switchd                 starts the background program
switch/
  daemon.py             listens for the shortcuts and runs each copy
  capture.py            asks the frontmost app what is selected and which file it is
  geometry.py           turns where you dragged into positions on the PDF page
  evidence.py           opens the PDF and reads letters, fonts, drawn lines and fills
  model.py              the basic pieces of text and font information everything shares
  glyphs.py             recovers letters whose identity the PDF has lost
  structure.py          rebuilds lines, paragraphs, lists and tables from the measurements
  columns.py            handles text laid out side by side in columns
  infer.py, vlm.py      the optional AI question for undecided regions
  pipeline.py           runs the stages in order and runs the content check
  emit.py               writes the result for documents, spreadsheets and chat
  gdocs.py              writes Google Docs' own clipboard format
  clipboard.py          reads from and writes to the clipboard
  history.py, menu.py   recent copies
  menubar.py            the menu bar icon and its messages
  editor.py, editor.html  the Fix Last Copy page
  config.py             settings from the environment or a .env file
  ui_events.py, history_observer.py  hand copy summaries to the Swift app
app/                    a native Swift window showing recent copies
package.py              builds Switch.app
tests/
  regression.py         every mistake found so far, checked through the real program
  render.py             lays the paste out in a browser at several widths and measures it
  preview.py            shows the PDF page and the paste side by side
  sweep.py              runs many real PDFs to catch invented tables and slowdowns
  publish.py, menubar.py, test_*.py  the clipboard, the menu and the app bundle
  fixtures/             small files the tests need
docs/plans/             design plans for larger features
REQUIREMENTS.md         the specification; codes like FR-14 and SR-1 in comments point here
approach2.md, ocr.md    research notes on alternatives and on scanned pages
```

### Running the tests

```bash
python3 tests/regression.py
```

Several tests use real PDFs that are not in the repository because they are
personal documents. Those tests skip themselves when the file is missing. Tests
that build their own PDF (such as `case_divider_through_a_space`) always run.

---

## What it cannot do yet

- **Maths.** Superscripts, subscripts and symbols work. Fractions, square roots
  and anything stacked vertically do not, because the PDF stores them as
  separate pieces with nothing tying them together.
- **Scanned pages.** A page that is a photo of text has no letters to read.
  Reading it would need text recognition, which is not built.
- **Tables with no lines.** Tables drawn with lines or shaded rows are read
  reliably. Tables held together only by spacing are much harder to tell apart
  from ordinary side-by-side text, and are often left as plain rows.
- **Very wide pages.** A landscape bank statement pasted into a portrait
  document may not fit, because the columns shrink but the text does not.
- **Google Docs cannot receive pictures** through its own format, so ⌥⇧D falls
  back to the normal copy when a selection is mostly images.
- **Other PDF viewers.** Carbon is built and tested against Preview.

---

## License

MIT. See [LICENSE](LICENSE).
