---
id: PLAN-20260818-fix-it-editor
type: plan
status: completed
parent_prd: null
parent_issue: null
parent_spec: user-request-2026-08-18-canva-style-fix-window
owner_persona: claude
target_persona: claude
created: 2026-08-18
updated: 2026-08-18
---

# "Fix It" Editor Plan

## Linked Artifacts

- Product request (2026-08-18): *"when we have a 'show me what will paste' window in the
  dashboard, let the user drag and drop nodes so that the arrangement is perfect. From there
  they can copy again and we will paste accurately."*
- Motivating document: `~/Downloads/JBL Speaker.pdf` (Amazon invoice) — the line-item table
  arrives as loose lines and the two address columns are interleaved. See `CLAUDE.md`,
  open item 10.
- Prior UI plans: `docs/plans/PLAN-20260816-switch-desktop-ui.md`,
  `docs/plans/PLAN-20260817-dynamic-copy-history.md`.

## Goal

After any capture, the user can open a window showing **what will paste**, rearrange it by
dragging, and press **Copy again**. The re-copy is exact by construction: no character is
ever typed, added or removed — only moved between the slots a destination understands.

## The one rule: slots, not pixels

Google Docs and Word understand paragraphs, lists and tables. A Canva-style "put this word
at this pixel" cannot travel to them — that gap is what the whole tool bridges. So the editor
shows the paste as **blocks** and every gesture is a change to structure we already build
(`switch/structure.py`: `Paragraph`, `Table`, `Divider`, `Picture`, `BoxGrid`), which
`emit.render()` already knows how to draw. Nothing new is invented for the paste; the user
only overrules where a line belongs.

## What the user can do (v1)

| gesture | structure change |
|---|---|
| drag a piece (part of a line) into another paragraph, or into a table cell | move a `Line` between blocks / cells |
| drag a piece onto the gap between two blocks | new `Paragraph` |
| "Join with previous" / "Split here" on a block | merge / split `Paragraph.lines` |
| bullet on/off | `Paragraph.kind` = listitem / paragraph |
| move a block up / down | reorder `blocks` |
| insert a table (rows × cols) at a gap; add / remove a row or column | new `Table(method="edited")` |
| borders on/off for a table | `Table.method` edited / columns |
| double-click a piece, click between two words → split it | `editor.split_line`: one `Line` becomes two at a character boundary; runs before/after, a straddling run split with its box shared proportionally |
| delete an empty paragraph / row / column | drop the empty container (never a piece) |

Not in v1: merged cells (`colspan`), editing inside a `BoxGrid` (shown as one opaque
block), typing text, changing fonts. Typing is deliberately out — the content check
(SR-1) is the reason the paste can be trusted.

## Architecture

```mermaid
flowchart LR
    A["hotkey → process()"] --> B["Result now also carries blocks, captured runs, shading, profile"]
    B --> C["Daemon keeps one EditSession (in memory)"]
    C --> D["Local editor server, 127.0.0.1, random port, random token; started on demand"]
    D -->|"GET /api/capture"| E["editor page: blocks → cards, pieces draggable"]
    E -->|"POST /api/preview (tree)"| F["render(blocks) → HTML preview"]
    E -->|"POST /api/copy (tree)"| G["render + verify + docs_payload → pasteboard on the main thread"]
```

- **`switch/editor.py`** — `EditSession`, `to_tree()` (blocks → JSON with a stable id per
  `Line`), `from_tree()` (JSON → blocks, ids resolved against the session; unknown or
  duplicated ids refused), `split_line()`, `finish()` (render → the same three checks
  `process()` runs → Docs form when the profile is docs), and `EditorServer`.
- **`switch/editor.html`** — one self-contained page, vanilla JS. Dragging is done with
  pointer events, not HTML5 drag-and-drop, so it works under synthetic input as well as a
  real mouse. Left: the blocks. Right: the live preview (server-rendered, so it *is* the paste).
- **`switch/daemon.py`** — stores the session on every capture; `jobs` queue so the
  pasteboard write stays on the main thread; log line with the URL; menu item
  **Fix Last Copy…** in the status menu.
- **Entry points**: the menu-bar status menu's **Fix Last Copy…** and the log's
  `fix a copy:` URL. (A Swift-dashboard button was built and then reverted 2026-08-18 at
  the user's request; the Swift app is untouched by this feature.)

## Privacy

The earlier plan avoided a port so no other process could read copied text. Here the port
is loopback-only, opened only when the user asks to fix a copy, and every request needs a
random token that lives in the URL the daemon itself opens. The session is in memory only.
Same standing as the history menu (C3): user-initiated copies, nothing watched.

## Why the re-copy is exact

`from_tree` never creates text: it arranges the *same* `Line` objects (or halves of one,
whose runs concatenate to the original) into new containers. `finish()` runs the identical
`verify` / `verify_text` / `verify_runs` chain as a fresh capture, against the runs the
capture recorded, so an edit that somehow lost or invented a character falls back to plain
text exactly as a bad capture would.

## Verification (what "done" means)

1. Open the page after a real capture of the JBL invoice, in Chrome, driven by hand:
   drag the eight header pieces and the row's values into an inserted table, split the
   piece that holds several cells' values, bullet off on the "* United felts" line, join
   the two address paragraphs the way the page has them.
2. Press **Copy again**; paste into a **fresh** Google Doc; look at it.
3. `python3 tests/regression.py` once — the capture path must not change (`Result` gains
   fields, `process()` gains nothing else).
4. New case: `to_tree` → `from_tree` round-trip on every regression page renders
   byte-identical HTML; a split piece re-joins to the same text; a tree naming an unknown id
   is refused.

## Tasks

- [x] `Result` carries `blocks`, `captured_runs`, `shading`, `profile`
- [x] `switch/editor.py`: session, tree in/out, split, finish, server
- [x] `switch/editor.html`
- [x] daemon: session, jobs queue, URL in log, menu item
- [~] Swift: Fix last copy button — built, then reverted at the user's request (dashboard left untouched)
- [x] hand test in Chrome + paste in a fresh Doc (⌥⇧C route; ⌥⇧D asserted only)
- [x] regression + new case (`fix-it editor`, 25 checks)

## What was verified, 2026-08-18

Real capture of `test_cases/JBL Speaker.pdf` through the daemon; in Chrome: bullet off,
piece dragged to a gap (new paragraph), Join, → Table, Header row, + Row, six cuts of the
merged amounts piece, seven drags into cells, a four-piece multi-select drag, Copy again;
pasted into a fresh Google Doc as a real table. Server refuses missing/duplicate/unknown
pieces, no-token requests and stale sessions. (The Swift dashboard button was built and reverted at the user's request.)

## UX redesign (2026-08-18, same day)

First build was rejected — "this is not drag and drop… terrible ux": a side panel of
identical chip-rows. Rebuilt `editor.html` so the left pane is **WYSIWYG cards**: each
area rendered as it will paste, a **⋮⋮ grip** to drag the whole area anywhere (a new
position, or into a cell), words draggable directly, controls in a hover toolbar. Server
API and tree unchanged, so `editor.py` and the 25-check case are untouched. Verified with
a real mouse: grip-drag reordered a card (preview updated live), double-click opened the
cut view.

## Known gaps

- Edited tables carry no column widths; Docs sizes them from content (a 12.8pt ₹ amount
  can still wrap in a narrow column). Same class as CLAUDE.md open item 1.
- Cutting a piece cannot be undone on the page (the parent no longer exists).
- No merged cells, no editing inside boxed layouts, no typing.
- The server also serves the last arrangement to anyone holding the URL on this machine;
  the token is the whole protection.
