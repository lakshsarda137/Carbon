# OCR — reading a page that is a picture

Written 2026-08-13. Everything with a number beside it was measured on this
machine, on documents in `~/Downloads`; everything else is called out as
unverified. Nothing here is built.

Context: `REQUIREMENTS.md` **NG4** says OCR of raster-only documents is out of
scope for v1. This document is the case for reopening that, and the design if it
is reopened. It does not change the non-goal on its own.

---

## 1. The problem

A page made from a photograph or a screenshot has no text in it. The characters
you can see are pixels, and nothing about them is stated anywhere in the file, so
no amount of reading the file will recover them. That much is obvious.

What is less obvious is that this is **three cases, not two**, because a great
many image PDFs carry a hidden text layer put there by whatever produced them — a
scanner, a phone scanning app, Google Drive, Adobe. The picture is what you see;
behind it sits invisible text from that tool's own OCR.

Measured over a 200-file sample of the 2,680 PDFs in `~/Downloads`, first page of
each:

| what the page is | share | what the app does today |
|---|---|---|
| real typed text | 163 / 200 | works |
| a picture, no text at all | **30 / 200 (15%)** | nothing at all — see below |
| a picture with hidden scanner text behind it | 2 / 200 | reads it fine; everything about how it *looks* is fiction |
| no text and no picture | 4 / 200 | nothing |
| unreadable | 1 / 200 | — |

Verified through the real path on three of them: the two picture-only pages
return **0 characters**; the scanned one returns **3,184 characters** and a full
rich result.

**15% is not an edge case.** It is roughly one document in seven of the user's
own corpus.

### The two failure shapes, and only one of them is loud

*Picture, no text.* Preview cannot select text that is not there, so there is
nothing to copy, `cap.text` is empty, and `process()` returns an empty result
before it reaches any of the machinery. The user gets the failure chime and no
explanation. **That is correct behaviour reported badly**: someone is looking at
words on a screen and the tool refuses without saying why. A message — *"this
page is a picture; there is no text in it to read"* — costs almost nothing and is
worth having whether or not OCR is ever built.

*Picture with hidden text.* This one produces output, so it looks like a success.
But the typeface, weight and sizes belong to whatever placeholder the scanner
used to line its words up behind the picture, not to anything a reader can see.
**Correct words, invented typography** — and the app's whole premise is that the
file tells the truth about how the text looks. Worth detecting (invisible text
under a full-page picture is easy to spot) and warning about, separately from
anything else here.

---

## 2. What was measured about recognition itself

Apple's Vision framework, `VNRecognizeTextRequest`, accurate level, language
correction off, fed a 3× render of the page. The PyObjC binding is **already
installed** — `import Vision` works today — so it adds nothing to the bundle.

Characters compared as a **bag, not a sequence**, which is the same measure
`Rendered`'s own content check uses and for the same reason: reading order
legitimately differs, and a sequence comparison punishes that as if it were an
error.

| page | characters the file has | missed | time |
|---|---|---|---|
| résumé | 3,435 | **7 (0.2%)** | 201ms |
| STAT 310 syllabus | 1,124 | **1 (0.1%)** | 128ms |
| ILTM programme | 2,806 | **29 (1.0%)** | 154ms |
| AU bank statement | 3,035 | **48 (1.6%)** | 255ms |
| transcripts | 474 | **12 (2.5%)** | 130ms |

So **98–99.9% of characters, in 130–255ms.** That fits the one-second budget with
room to spare.

### Three findings that matter more than the accuracy figure

**The recognition is not the weak half; the grouping is.** On the résumé Vision
read every character correctly and still scored 98% when the same text was
compared as a *sequence* — purely because it stitched the lines together in a
different order. This is the single most important result here, because deciding
what belongs with what is exactly what this codebase already does well. Take the
words and their positions; throw Vision's own line and paragraph grouping away.

**The first call takes 30 seconds.** It loads its models. Every call afterwards is
around 150ms. Measured: 32,614ms then 223ms on the identical input. Anything
built here must run one throwaway recognition at startup or the first user will
think the tool has hung.

**A page proved the point better than the clean ones.** The transcripts page is
87% covered by an embedded picture. The file itself holds 474 characters; Vision
read **799** — it read the table *inside the picture*, which no amount of reading
the file recovers.

### Word rectangles exist, and they are the whole design

`VNRecognizedText.boundingBoxForRange:error:` returns a rectangle for **any range
of characters** in a recognised line, so one per word is simply asking for it.
Verified on the syllabus: 90 words, each with its own rectangle, each at full
confidence, plus a confidence score per line.

    'PROBABILITY'   conf 1.00   x 0.308-0.480   y 0.843-0.862
    'AND'           conf 1.00   x 0.483-0.541   y 0.843-0.862
    'STATISTICS'    conf 1.00   x 0.544-0.692   y 0.843-0.862

That is the same shape of input `extract_runs` already produces.

### Settings that are not optional

- **Accurate level, not fast.** The fast level is where the engine's reputation
  comes from.
- **Language correction off.** Left on it rewrites things that are not words —
  reference numbers, codes, amounts — which is the last thing wanted on a bank
  statement.
- **Resolution is the biggest single lever**, and the usual reason recognition
  looks terrible is that it was handed a page rendered at screen size. Pull the
  embedded picture out at its own native size rather than rendering the page at
  72dpi; a screenshot taken on a modern display carries twice the detail of what
  is on screen. (Measured at 2× vs 4× on clean pages the difference was small,
  but those pages were rendered from vector text, which is the best possible
  input. Unverified on a real screenshot.)

---

## 3. The architecture

**Recognition should know nothing about layout, and the layout code should know
nothing about pictures.**

The app already reads a page as a list of runs, each with the rectangle it
occupies, plus the rules and fills drawn around them. Everything after that point
— indentation, wrapped paragraphs, tables, lists, right-hand stops — is worked
out from those rectangles and never looks at the file again. So **anything else
that can produce that same list gets every existing rule for free.**

The design is therefore one adapter that builds a synthetic page, not a parallel
pipeline. Four pieces, and only one of them is OCR:

| piece | where it comes from | risk |
|---|---|---|
| the characters | the recogniser | the only part that can be wrong |
| where they sit | free — a rectangle per word | none |
| rules and tables | **the pixels, not the recogniser** | low |
| bold, size, slant | measured off the picture | medium |

**Rules and tables are the easy part, which is counter-intuitive.** A drawn line
in a picture is a long thin run of dark pixels, and finding those is one of the
oldest and most dependable operations in image processing — no model, a few
milliseconds, and indifferent to what the words say. `find_ruled_tables` already
prefers a drawn lattice over anything guessed, so a screenshot of a bordered
table feeds straight into the path this project trusts most. A table drawn as
alternating shaded rows goes to `find_bands` the same way.

**Emphasis and size are measured, not recognised.** Letter height gives size,
stroke thickness relative to that height gives weight, slant gives italic. That
suits `_relative_emphasis`, which already decides bold by comparing a run against
the rest of the page rather than by trusting any absolute value.

**Keep the recogniser behind one narrow boundary** — picture in, words and
rectangles out. Then quality is a substitution rather than a rewrite. Start with
Vision, since it costs nothing and is already installed. If it later proves
insufficient, the drop-in is an ONNX build of PaddleOCR (~10–20MB of models, no
heavyweight framework). **Nothing in the numbers above says that is needed yet.**

---

## 4. What this costs, and it is not small

**SR-1 does not survive this path.** Today the file states what the characters
are, so the content check can prove nothing was invented. A picture states
nothing, so there is no ground truth to compare against and the check has no
meaning on a recognised page.

That is not a reason to refuse the feature — it is a reason to **label it**.
Output from this route has to be marked as recognised rather than read, and words
the engine was unsure of have to be reported (SR-2), exactly as unpublished
encodings and inferred glyph identities already are. The same doctrine as
`glyphs.py`: a model may be believed only inside a closed loop, and where no such
loop exists the uncertainty is disclosed rather than hidden.

---

## 5. How to test it without a single image-only document

This is the part worth keeping. **163 of the 200 sampled pages have text that can
be read properly.** Render one of them to a picture, run it through the new path,
and compare against what the normal path produces on the same page.

That yields an accuracy figure for *both* halves — the words and the layout — on
any document in the corpus, before an image-only PDF is involved at all. The
layout half is the interesting one, and it is measurable in exactly the way this
project already measures blast radius: same page, two routes, diff the emitted
HTML.

Build order follows from that: the adapter and the pixel rule-finding first,
since both are deterministic and testable this way; the recogniser after, when
there is a harness that can say how good it is.

---

## 6. Not verified

- Anything about a **real** screenshot. Every number above came from a page
  rendered out of vector text, which is the friendliest possible input.
- Whether native-resolution extraction of an embedded picture beats rendering the
  page — argued, not measured.
- Deriving weight and slant from pixels. Plausible, standard, untried here.
- Handwriting: excluded by agreement, not measured.
- Maths: Vision scores near zero on the formula sheet, but that page is already
  at the app's own ceiling for unrelated reasons, so it costs nothing new.
