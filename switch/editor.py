"""The "fix it" window: what will paste, rearranged by hand, copied again.

A capture leaves behind the structure the renderer drew from -- paragraphs,
tables, dividers, pictures, each holding the *lines* the file supplied. This
module hands that structure to a page in the browser as a tree of ids, takes an
edited tree back, and rebuilds the same blocks with the same lines in the new
arrangement. Nothing here types a character: the user only overrules where a
line belongs, and `finish` runs the identical checks a fresh capture runs before
anything reaches the pasteboard (SR-1).

Slots, not pixels. Google Docs and Word understand paragraphs, lists and tables
and nothing else, so the editor offers exactly those containers -- a
Canva-style "this word at this pixel" could not travel to either destination,
and closing that gap is what the rest of this program is for.

The page is served on the loopback interface only, on a port chosen by the
system, and every request must carry a token that exists nowhere but in the URL
this process itself opens. The server is started the first time it is asked
for; nothing listens until the user asks to fix a copy.
"""

from __future__ import annotations

import base64
import html as html_mod
import json
import secrets
import threading
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from .emit import Rendered, render, render_grid, render_message, verify, verify_runs, verify_text
from .model import Line, Run
from .structure import BoxGrid, Divider, Paragraph, Picture, Table, same_visual_line

PAGE = Path(__file__).with_name("editor.html")


class EditError(ValueError):
    """An edited tree that cannot be turned back into blocks. Never fatal."""


# ---------------------------------------------------------------------------
# The session: one capture, held in memory, rearranged in place
# ---------------------------------------------------------------------------


@dataclass
class EditSession:
    blocks: list
    captured_runs: list[Run]
    shading: object
    profile: str
    source: str
    plain_text: str
    warnings: list[str] = field(default_factory=list)
    # Which capture this is. The page sends it back with every request, so an
    # arrangement of one copy can never be pasted as a later one.
    session_id: str = field(default_factory=lambda: secrets.token_urlsafe(6))
    lock: threading.Lock = field(default_factory=threading.Lock)
    # id -> Line, over every line in every block. Ids are handed to the page and
    # come back in the edited tree; a split mints two new ones.
    lines: dict[int, Line] = field(default_factory=dict)
    # id -> block, for the blocks the page shows but does not take apart
    # (pictures, dividers, boxed layouts). They move as a whole.
    opaque: dict[str, object] = field(default_factory=dict)
    _next: int = 0

    def __post_init__(self) -> None:
        # How the capture arranged things, for Reset. Same objects, so a split
        # (which edits a block in place) shows up here too -- as it must,
        # since the piece it replaced no longer exists.
        self.original: list = list(self.blocks)
        self._index()

    # -- identity ------------------------------------------------------------

    def _index(self) -> None:
        self.lines.clear()
        self.opaque.clear()
        by_id: dict[int, int] = {}  # id(Line) -> our id
        for b in self.blocks:
            for line in _lines_of(b):
                if id(line) not in by_id:
                    by_id[id(line)] = self._mint()
                    self.lines[by_id[id(line)]] = line
            if isinstance(b, (Picture, Divider, BoxGrid)):
                self.opaque[f"x{self._mint()}"] = b
        self._ids = by_id

    def _mint(self) -> int:
        self._next += 1
        return self._next

    def line_id(self, line: Line) -> int:
        return self._ids[id(line)]

    def opaque_id(self, block) -> str:
        for k, v in self.opaque.items():
            if v is block:
                return k
        raise KeyError(type(block).__name__)


def _lines_of(block) -> list[Line]:
    if isinstance(block, Paragraph):
        return list(block.lines)
    if isinstance(block, Table):
        return block.all_lines
    return []


# ---------------------------------------------------------------------------
# Blocks -> tree
# ---------------------------------------------------------------------------


def _piece_html(line: Line) -> str:
    """The piece as the page shows it: bold, italic, underline, colour, and the
    text -- not the full run style, which is the preview pane's job."""
    out: list[str] = []
    for r in line.runs:
        esc = html_mod.escape(r.text)
        if r.italic:
            esc = f"<i>{esc}</i>"
        if r.bold:
            esc = f"<b>{esc}</b>"
        if r.underline:
            esc = f"<u>{esc}</u>"
        if r.superscript:
            esc = f"<sup>{esc}</sup>"
        elif r.subscript:
            esc = f"<sub>{esc}</sub>"
        if r.color and r.color != 0x000000:
            esc = f'<span style="color:#{r.color:06x}">{esc}</span>'
        out.append(esc)
    return "".join(out)


def _piece(session: EditSession, line: Line) -> dict:
    return {
        "id": session.line_id(line),
        "html": _piece_html(line),
        "text": line.text,
        "words": _word_offsets(line.text),
    }


def _word_offsets(text: str) -> list[int]:
    """Character offsets at which the piece may be split: between two words."""
    out: list[int] = []
    for i in range(1, len(text)):
        if text[i - 1] != " " and text[i] == " ":
            # Split after the run of spaces, so neither half begins with one.
            j = i
            while j < len(text) and text[j] == " ":
                j += 1
            if j < len(text):
                out.append(j)
    return out


def _rows(session: EditSession, lines: list[Line]) -> list[list[dict]]:
    """Pieces grouped by the visual line they sit on, in order."""
    rows: list[list[dict]] = []
    prev: Line | None = None
    for line in lines:
        if prev is not None and rows and same_visual_line(prev, line):
            rows[-1].append(_piece(session, line))
        else:
            rows.append([_piece(session, line)])
        prev = line
    return rows


def to_tree(session: EditSession, source_blocks: list | None = None) -> dict:
    blocks: list[dict] = []
    for b in session.blocks if source_blocks is None else source_blocks:
        if isinstance(b, Paragraph):
            blocks.append(
                {
                    "type": "paragraph",
                    "kind": b.kind,
                    "level": b.level,
                    "marker": b.marker,
                    "rows": _rows(session, b.lines),
                }
            )
        elif isinstance(b, Table):
            blocks.append(
                {
                    "type": "table",
                    "borders": b.method not in ("banded", "columns"),
                    "header_rows": b.header_rows,
                    "method": b.method,
                    "rows": [
                        [{"pieces": [_piece(session, l) for l in cell]} for cell in row]
                        for row in b.cells
                    ],
                    "beside": [_piece(session, l) for l in b.beside],
                }
            )
        elif isinstance(b, Divider):
            blocks.append({"type": "divider", "id": session.opaque_id(b)})
        elif isinstance(b, Picture):
            blocks.append(
                {
                    "type": "picture",
                    "id": session.opaque_id(b),
                    "png": "data:image/png;base64," + base64.b64encode(b.png).decode()
                    if b.png
                    else "",
                }
            )
        elif isinstance(b, BoxGrid):
            n = len(b.cells)
            chars = sum(len(r.text) for r in b.runs)
            blocks.append(
                {
                    "type": "boxgrid",
                    "id": session.opaque_id(b),
                    "label": f"Boxed layout: {n} box{'es' if n != 1 else ''}, {chars} characters",
                }
            )
        else:  # pragma: no cover - a block kind added later
            blocks.append({"type": "unknown", "label": type(b).__name__})
    return {
        "session": session.session_id,
        "source": session.source,
        "profile": session.profile,
        "warnings": list(session.warnings),
        "blocks": blocks,
    }


# ---------------------------------------------------------------------------
# Tree -> blocks
# ---------------------------------------------------------------------------


def _bbox(lines: list[Line]) -> tuple[float, float, float, float]:
    boxes = [l.bbox for l in lines if l.runs]
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def from_tree(session: EditSession, tree: dict) -> list:
    """The blocks an edited tree describes, built from the session's own lines.

    Every line id must be one the session handed out, and each may appear once:
    a tree that drops a line loses text, one that repeats it invents some, and
    either would fail the content check downstream -- refusing here gives the
    page a reason it can show instead.
    """
    if not isinstance(tree, dict) or not isinstance(tree.get("blocks"), list):
        raise EditError("not a tree")
    seen: set[int] = set()

    def take(piece) -> Line:
        try:
            pid = int(piece["id"] if isinstance(piece, dict) else piece)
        except (KeyError, TypeError, ValueError):
            raise EditError("a piece without an id")
        if pid not in session.lines:
            raise EditError(f"unknown piece {pid}")
        if pid in seen:
            raise EditError(f"piece {pid} used twice")
        seen.add(pid)
        return session.lines[pid]

    # A block the page did not touch comes back as the object the capture
    # built, so everything the analysis measured about it (drawn markers, column
    # widths, borders) survives and an unedited tree renders byte for byte what
    # the capture did.
    originals: dict[tuple, object] = {}
    for b in session.blocks:
        if isinstance(b, Paragraph):
            originals[("p", tuple(id(l) for l in b.lines), b.kind, b.level, b.marker)] = b
        elif isinstance(b, Table):
            originals[
                (
                    "t",
                    tuple(tuple(tuple(id(l) for l in cell) for cell in row) for row in b.cells),
                    tuple(id(l) for l in b.beside),
                    b.header_rows,
                    b.method not in ("banded", "columns"),
                )
            ] = b

    out: list = []
    for node in tree["blocks"]:
        kind = node.get("type")
        if kind == "paragraph":
            lines = [take(p) for row in node.get("rows", []) for p in row]
            if not lines:
                continue  # an emptied paragraph is nothing; the page removes it too
            pkind = node.get("kind", "paragraph")
            if pkind not in ("paragraph", "heading", "listitem"):
                raise EditError(f"unknown paragraph kind {pkind!r}")
            level = max(0, int(node.get("level", 0) or 0))
            marker = str(node.get("marker", "") or "")
            if pkind == "listitem" and not marker:
                # A bullet the page switched on. `*` is what a drawn bullet is
                # recorded as; the renderer draws the destination's own.
                marker = "*"
            if pkind != "listitem":
                marker = ""
            same = originals.get(("p", tuple(id(l) for l in lines), pkind, level, marker))
            out.append(
                same
                if same is not None
                else Paragraph(lines=lines, kind=pkind, level=level, marker=marker)
            )
        elif kind == "table":
            rows = node.get("rows", [])
            if not isinstance(rows, list) or not rows:
                continue
            ncols = max((len(r) for r in rows), default=0)
            if ncols == 0:
                continue
            cells = [
                [[take(p) for p in (r[c].get("pieces", []) if c < len(r) else [])] for c in range(ncols)]
                for r in rows
            ]
            beside = [take(p) for p in node.get("beside", [])]
            all_lines = [l for row in cells for cell in row for l in cell] + beside
            if not all_lines:
                continue
            method = str(node.get("method") or "edited")
            borders = bool(node.get("borders", True))
            if borders and method in ("banded", "columns"):
                method = "edited"
            if not borders and method not in ("banded", "columns"):
                method = "columns"
            header_rows = max(0, min(int(node.get("header_rows", 0) or 0), len(cells)))
            same = originals.get(
                (
                    "t",
                    tuple(tuple(tuple(id(l) for l in cell) for cell in row) for row in cells),
                    tuple(id(l) for l in beside),
                    header_rows,
                    borders,
                )
            )
            if same is not None:
                out.append(same)
                continue
            table = Table(
                cells=cells,
                header_rows=header_rows,
                confidence=1.0,
                method=method,
                bbox=_bbox(all_lines),
                merged=[False] * len(cells),
            )
            if beside:
                table.beside = beside
                table.beside_x0 = min(l.bbox[0] for l in beside)
                table.beside_right = max(l.bbox[2] for l in beside)
            out.append(table)
        elif kind in ("divider", "picture", "boxgrid"):
            block = session.opaque.get(str(node.get("id")))
            if block is None:
                raise EditError(f"unknown block {node.get('id')!r}")
            out.append(block)
        else:
            raise EditError(f"unknown block type {kind!r}")

    # Every piece the page was given must come back: a dropped one is lost text.
    missing = [pid for pid in session.lines if pid not in seen]
    if missing:
        raise EditError(f"{len(missing)} piece(s) missing from the tree")
    return out


# ---------------------------------------------------------------------------
# Splitting a piece
# ---------------------------------------------------------------------------


def split_line(line: Line, offset: int) -> tuple[Line, Line]:
    """Two lines whose texts concatenate to `line.text`, cut at `offset`.

    Runs before the cut go left, after it right; a run the cut passes through
    becomes two runs sharing its box in proportion to their characters. The
    right half loses the spaces the cut sits after (they are the gap between
    the two, and neither piece should begin with one) -- so this is the one
    operation that removes characters, and it removes only spaces, which the
    content check discards anyway (`fold`).
    """
    text = line.text
    if not 0 < offset < len(text):
        raise EditError("cannot split there")
    left: list[Run] = []
    right: list[Run] = []
    pos = 0
    for r in line.runs:
        start, end = pos, pos + len(r.text)
        pos = end
        if end <= offset:
            left.append(r)
        elif start >= offset:
            right.append(r)
        else:
            k = offset - start
            x0, y0, x1, y1 = r.bbox
            share = k / max(1, len(r.text))
            xm = x0 + (x1 - x0) * share
            left.append(replace(r, text=r.text[:k], bbox=(x0, y0, xm, y1)))
            right.append(replace(r, text=r.text[k:], bbox=(xm, y0, x1, y1)))
    # Trailing spaces of the left half and leading of the right are the gap.
    while right and right[0].text.strip() == "":
        right.pop(0)
    if right and right[0].text.startswith(" "):
        r0 = right[0]
        stripped = r0.text.lstrip(" ")
        n = len(r0.text) - len(stripped)
        x0, y0, x1, y1 = r0.bbox
        right[0] = replace(r0, text=stripped, bbox=(x0 + (x1 - x0) * n / len(r0.text), y0, x1, y1))
    while left and left[-1].text.strip() == "":
        left.pop()
    if left and left[-1].text.endswith(" "):
        r1 = left[-1]
        stripped = r1.text.rstrip(" ")
        n = len(r1.text) - len(stripped)
        x0, y0, x1, y1 = r1.bbox
        left[-1] = replace(r1, text=stripped, bbox=(x0, y0, x1 - (x1 - x0) * n / len(r1.text), y1))
    if not left or not right:
        raise EditError("cannot split there")
    return Line(runs=left, page=line.page), Line(runs=right, page=line.page)


def split_in_session(session: EditSession, pid: int, offset: int) -> tuple[int, int]:
    """Split piece `pid` at `offset`, everywhere it appears: the registry, the
    blocks, and the captured runs (each half descends from a captured run, so
    traceability is kept by replacing the parent with its children)."""
    line = session.lines.get(pid)
    if line is None:
        raise EditError(f"unknown piece {pid}")
    a, b = split_line(line, offset)
    ia, ib = session._mint(), session._mint()
    session.lines[ia] = a
    session.lines[ib] = b
    del session.lines[pid]
    session._ids[id(a)] = ia
    session._ids[id(b)] = ib

    def swap(lines: list[Line]) -> list[Line]:
        out: list[Line] = []
        for l in lines:
            if l is line:
                out.extend([a, b])
            else:
                out.append(l)
        return out

    seen: set[int] = set()
    for blk in session.blocks + session.original:
        if id(blk) in seen:
            continue
        seen.add(id(blk))
        if isinstance(blk, Paragraph):
            blk.lines = swap(blk.lines)
        elif isinstance(blk, Table):
            blk.cells = [[swap(cell) for cell in row] for row in blk.cells]
            blk.beside = swap(blk.beside)
    parents = {id(r) for r in line.runs}
    halves = [r for r in a.runs + b.runs]
    kept = [r for r in session.captured_runs if id(r) not in parents]
    session.captured_runs = kept + halves
    return ia, ib


# ---------------------------------------------------------------------------
# From blocks to a paste
# ---------------------------------------------------------------------------


def finish(session: EditSession, blocks: list) -> Rendered:
    """Render the arrangement and check it exactly as `process` would."""
    warnings: list[str] = []
    if session.profile == "spreadsheet":
        rendered = render_grid(blocks, warnings)
    elif session.profile == "message":
        rendered = render_message(blocks, warnings)
    else:
        rendered = render(blocks, warnings, session.shading)
    captured_text = "".join(r.text for r in session.captured_runs)
    ok, message = verify(rendered, captured_text) if rendered.html else (True, "")
    if ok:
        ok, message = verify_text(rendered, captured_text)
    if ok:
        ok, message = verify_runs(blocks, session.captured_runs)
    if not ok:
        warnings.append(f"integrity check failed ({message}); falling back to plain text")
        rendered = Rendered(html="", text=session.plain_text, warnings=warnings)
    elif session.profile == "docs" and rendered.html:
        try:
            from .gdocs import docs_payload

            rendered.docs, reason, pictures = docs_payload(rendered.html)
        except Exception as exc:  # pragma: no cover
            rendered.docs, reason, pictures = None, repr(exc), 0
        if rendered.docs is None:
            warnings.append(f"Docs form not offered: {reason}; Docs will read the HTML")
    rendered.warnings = list(rendered.warnings) + [w for w in warnings if w not in rendered.warnings]
    rendered.integrity_ok = ok
    return rendered


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------


class EditorServer:
    """Loopback HTTP, one session at a time.

    `publish(rendered, label)` is called for "Copy again" and must put the
    representations on the pasteboard -- the daemon hands in a function that
    hops to the main thread and waits, because AppKit's pasteboard is only safe
    there. `log` gets one line per action.
    """

    def __init__(self, publish: Callable[[Rendered, str], None], log: Callable[[str], None]):
        self.publish = publish
        self.log = log
        self.session: EditSession | None = None
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        # One secret for the life of the process, so the URL in the log and the
        # menu stays the same from one capture to the next.
        self.token = secrets.token_urlsafe(16)

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self.httpd is not None:
            return
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):  # quiet
                pass

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

            def _authorised(self) -> bool:
                q = parse_qs(urlsplit(self.path).query)
                return secrets.compare_digest(q.get("t", [""])[0], server.token)

            def do_GET(self):
                path = urlsplit(self.path).path
                if not self._authorised():
                    return self._send(403, b"forbidden", "text/plain")
                if path == "/":
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if path == "/api/capture":
                    sess = server.session
                    if sess is None:
                        return self._json(404, {"ok": False, "error": "nothing has been copied yet"})
                    q = parse_qs(urlsplit(self.path).query)
                    with sess.lock:
                        if q.get("original", [""])[0] == "1":
                            return self._json(200, to_tree(sess, sess.original))
                        return self._json(200, to_tree(sess))
                return self._send(404, b"not found", "text/plain")

            def do_POST(self):
                path = urlsplit(self.path).path
                if not self._authorised():
                    return self._send(403, b"forbidden", "text/plain")
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._json(400, {"ok": False, "error": "bad json"})
                try:
                    if path == "/api/preview":
                        return self._json(200, server.preview(body))
                    if path == "/api/copy":
                        return self._json(200, server.copy(body))
                    if path == "/api/split":
                        return self._json(200, server.split(body))
                except EditError as exc:
                    return self._json(409, {"ok": False, "error": str(exc)})
                except Exception as exc:  # pragma: no cover - keep the page alive
                    server.log(f"  ! editor: {exc!r}")
                    return self._json(500, {"ok": False, "error": repr(exc)})
                return self._send(404, b"not found", "text/plain")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str | None:
        if self.httpd is None:
            return None
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/?t={self.token}"

    def offer(self, session: EditSession) -> None:
        """A new capture replaces whatever was being edited."""
        self.session = session

    # -- actions ------------------------------------------------------------

    def preview(self, body: dict) -> dict:
        sess = self.session
        if sess is None:
            raise EditError("nothing captured yet")
        if body.get("session") != sess.session_id:
            raise EditError("a newer copy has replaced this one; reload the page")
        with sess.lock:
            blocks = from_tree(sess, body)
            sess.blocks = blocks  # the page's arrangement is now the session's
            rendered = finish(sess, blocks)
        return {
            "ok": rendered.integrity_ok,
            "html": rendered.html,
            "text": rendered.text,
            "warnings": rendered.warnings,
        }

    def copy(self, body: dict) -> dict:
        sess = self.session
        if sess is None:
            raise EditError("nothing captured yet")
        if body.get("session") != sess.session_id:
            raise EditError("a newer copy has replaced this one; reload the page")
        with sess.lock:
            blocks = from_tree(sess, body)
            sess.blocks = blocks
            rendered = finish(sess, blocks)
        self.publish(rendered, f"{sess.source} (fixed)")
        self.log(
            f"  editor: copied again — {len(rendered.text)} chars | "
            f"{'rich' if rendered.html else 'plain text only'}"
            + (f" +docs form ({len(rendered.docs) // 1024}KB)" if rendered.docs else "")
        )
        for w in rendered.warnings:
            self.log(f"  ! {w}")
        return {"ok": rendered.integrity_ok, "warnings": rendered.warnings, "rich": bool(rendered.html)}

    def split(self, body: dict) -> dict:
        sess = self.session
        if sess is None:
            raise EditError("nothing captured yet")
        if body.get("session") != sess.session_id:
            raise EditError("a newer copy has replaced this one; reload the page")
        with sess.lock:
            # The page's arrangement first, so the split lands where the piece
            # now lives rather than where the capture put it.
            if isinstance(body.get("blocks"), list):
                sess.blocks = from_tree(sess, body)
            ia, ib = split_in_session(sess, int(body["piece"]), int(body["offset"]))
            a, b = sess.lines[ia], sess.lines[ib]
            return {"ok": True, "pieces": [_piece(sess, a), _piece(sess, b)]}
