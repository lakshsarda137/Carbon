"""Recovering characters the file's own text map has lost.

A PDF names each glyph's character in a ToUnicode map, and some producers write
that map broken: Stripe's invoices map the hyphens, dashes and plus signs of a
phone number to U+0000, because the subsetter could not reverse an OpenType
feature substitution. MuPDF reports those characters as U+FFFD, and a paste
that carries "831�425�9504" destroys content the page displays
perfectly well.

Recovery climbs two rungs, strongest first, and the justification differs per
rung -- keep them distinct:

1. **The embedded font's own tables.** A font file carries its own cmap
   (unicode -> glyph) and its own glyph names ("hyphen", "endash", named in
   Adobe's published glyph list). Inverting those is the same act as decoding
   Symbol (`model.SYMBOL_TO_UNICODE`): *recovering* what the document says from
   a published mapping, not guessing. Nothing is accepted from this rung that
   the font itself does not state.

2. **A model, inside a closed verification loop.** When the subsetter stripped
   the font's tables too (Stripe strips both), the glyph's identity survives
   only in its outline. A model is shown the rasterised outline -- one glyph,
   no document text, no page context -- and proposes a character. The proposal
   is then *verified*: the same character is rasterised from reference faces
   and compared against the glyph's own shape and metrics, and only a match is
   accepted (SR-1: a wrong answer is rejected, not shipped). The loop rejects
   inconsistent proposals; it deliberately does not adjudicate within a
   shape-degenerate family (a wide hyphen and an en dash, "0" and "o") --
   no reader shown one isolated glyph could either.

Rewriting `Run.text` here is the sanctioned exception SR-1 already makes for
Symbol: the text being replaced is a placeholder that says "unknown", not a
character of the document. Everything that stays unknown stays U+FFFD and is
reported (SR-2).

Recovery runs *after* the selection is located, never at extraction: the
application reports these characters as U+FFFD too, and location depends on the
file and the application still folding alike.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path

import fitz

from .config import SETTINGS
from .model import Run, clean_font_name
from .vlm import chat_json

# The codepoints an extractor uses for "the map does not say": MuPDF writes
# U+FFFD, and a raw ToUnicode gap arrives as U+0000.
UNKNOWN_CHARS = ("�", "\x00")

# Rasterisation canvas: one em is EM pixels, the baseline sits at 1.4 em from
# the top, and the glyph starts PAD pixels in. Both sides of every comparison
# are drawn on this same canvas, so canvas choices cancel out.
EM = 100.0
PAD = 50.0
GRID = 40  # the normalised-shape raster is GRID x GRID

# Verification gates, measured on real documents (Inter subset vs the reference
# faces below). Correct and confusable letterforms overlap on any absolute
# threshold (a correct "1" and a wrong "8"-for-"a" both score 0.76), but the
# correct character consistently scores *highest* for its own glyph -- so an
# alphanumeric proposal must also win a tournament against every other
# alphanumeric, within a margin that lets genuine shape twins ("0"/"o") tie
# and stay with the model's pick.
IOU_ALNUM = 0.70
IOU_OTHER = 0.55
TOURNAMENT_MARGIN = 0.03
ALNUM_REPERTOIRE = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)
RATIO_LO, RATIO_HI = 0.62, 1.6  # width / height / advance, glyph vs reference
CENTRE_TOL = 0.22  # em; keeps "_" from passing for a dash, "," for "'"
RATIO_FLOOR = 0.04  # em; a hairline's thickness must not divide by ~zero

# Look-alike families. The model is asked for the plain ASCII form of an
# ambiguous shape, so an en dash comes back as "-" -- which the width gates
# then rightly reject. When a proposal fails verification, its siblings are
# tried against the same gates: the model names the family, and the glyph's
# own measurements pick the member. Nothing outside the proposal's family is
# ever considered.
FAMILIES = [
    "-–—−‐‑",  # hyphens, dashes, minus
    "'’‘′",  # single quotes and prime
    '"”“″',  # double quotes and double prime
    "·•.",  # dots
]

# Faces a proposal is verified against. A match against any one accepts: the
# claim is "this character, in some reasonable design", not "this face".
REFERENCE_FONTS = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
]

# Model answers survive to disk so each distinct glyph is ever identified once.
# Only *accepted* answers are stored: caching a rejection would forbid a better
# model from ever retrying it.
CACHE_PATH = Path.home() / "Library" / "Caches" / "switch" / "glyphs.json"

# At most this many model calls per capture; a page of unknowns must not stall
# the hotkey indefinitely.
MAX_MODEL_CALLS = 6

# An inkless glyph advancing at least this fraction of an em is whitespace;
# below it, a blank is an artifact and stays unknown.
BLANK_ADVANCE = 0.05

logging.getLogger("fontTools").setLevel(logging.ERROR)

# Glyph identities are fetched concurrently -- the model round trip is seconds
# and the only part worth parallelising. Neither MuPDF nor a lazily-loaded
# TTFont is thread-safe, so every section that touches either takes this lock;
# only the network call itself runs unlocked.
import threading

_FONT_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# Rasterisation: fontTools outlines drawn through fitz, one path for both the
# mystery glyph and every reference character it is compared against.
# ---------------------------------------------------------------------------


def _fitz_pen(glyph_set, shape, scale, ox, oy):
    from fontTools.pens.basePen import BasePen

    class _Pen(BasePen):
        def __init__(self):
            super().__init__(glyph_set)
            self.start = self.cur = None

        def _pt(self, p):
            return fitz.Point(ox + p[0] * scale, oy - p[1] * scale)

        def _moveTo(self, p):
            self.start = self.cur = self._pt(p)

        def _lineTo(self, p):
            q = self._pt(p)
            shape.draw_line(self.cur, q)
            self.cur = q

        def _curveToOne(self, p1, p2, p3):
            a, b, c = self._pt(p1), self._pt(p2), self._pt(p3)
            shape.draw_bezier(self.cur, a, b, c)
            self.cur = c

        def _closePath(self):
            if self.cur != self.start:
                shape.draw_line(self.cur, self.start)
            self.cur = self.start

    return _Pen()


def _raster(tt, glyph_name) -> dict | None:
    """Ink pixels and em-relative metrics for one glyph, or None if blank."""
    with _FONT_LOCK:
        return _raster_locked(tt, glyph_name)


def _raster_locked(tt, glyph_name) -> dict | None:
    try:
        upm = tt["head"].unitsPerEm
        glyph_set = tt.getGlyphSet()
        if glyph_name not in glyph_set:
            return None
        doc = fitz.open()
        page = doc.new_page(width=3 * EM, height=2 * EM)
        shape = page.new_shape()
        pen = _fitz_pen(glyph_set, shape, EM / upm, PAD, EM * 1.4)
        glyph_set[glyph_name].draw(pen)
        shape.finish(fill=(0, 0, 0), color=None, even_odd=False)
        shape.commit()
        pix = page.get_pixmap(colorspace=fitz.csGRAY)
        advance = tt["hmtx"][glyph_name][0] / upm
    except Exception:
        return None
    w, h, samples, n = pix.width, pix.height, pix.samples, pix.n
    pixels = {
        (x, y) for y in range(h) for x in range(w) if samples[(y * w + x) * n] < 128
    }
    if not pixels:
        return None
    xs = [p[0] for p in pixels]
    ys = [p[1] for p in pixels]
    return {
        "pixels": pixels,
        "png": pix.tobytes("png"),
        "x0": min(xs), "x1": max(xs) + 1, "y0": min(ys), "y1": max(ys) + 1,
        "width": (max(xs) + 1 - min(xs)) / EM,
        "height": (max(ys) + 1 - min(ys)) / EM,
        "centre": (EM * 1.4 - (min(ys) + max(ys) + 1) / 2.0) / EM,
        "advance": advance,
    }


def _shape_grid(g: dict) -> set:
    """The ink normalised to its own bounding box, on a fixed raster.

    Normalising discards absolute size and position -- those are judged
    separately as metrics -- so that a face that draws its hyphen higher or
    wider than another still matches on what the shape *is*.
    """
    out = set()
    bw, bh = g["x1"] - g["x0"], g["y1"] - g["y0"]
    sx, sy = GRID / bw, GRID / bh
    # Each source pixel covers a *range* of grid cells. Mapping it to a single
    # cell leaves a glyph smaller than the grid as a sparse lattice, and two
    # solid bars of different heights then land on misaligned lattices and
    # score near zero against each other.
    for x, y in g["pixels"]:
        gx0 = int((x - g["x0"]) * sx)
        gx1 = min(GRID - 1, int((x + 1 - g["x0"]) * sx - 1e-9))
        gy0 = int((y - g["y0"]) * sy)
        gy1 = min(GRID - 1, int((y + 1 - g["y0"]) * sy - 1e-9))
        for cx in range(gx0, gx1 + 1):
            for cy in range(gy0, gy1 + 1):
                out.add((cx, cy))
    return out


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

_reference_cache: dict[str, "object"] = {}
_reference_raster_cache: dict[tuple[str, str], dict | None] = {}


def _reference_rasters(char: str):
    """The character drawn in each reference face that carries it."""
    from fontTools.ttLib import TTFont

    for path in REFERENCE_FONTS:
        with _FONT_LOCK:
            tt = _reference_cache.get(path)
            if tt is None:
                try:
                    tt = TTFont(path, fontNumber=0, lazy=True)
                except Exception:
                    tt = False
                _reference_cache[path] = tt
            if not tt:
                continue
            key = (path, char)
            if key not in _reference_raster_cache:
                try:
                    name = tt.getBestCmap().get(ord(char))
                except Exception:
                    name = None
                _reference_raster_cache[key] = _raster(tt, name) if name else None
            ref = _reference_raster_cache[key]
        if ref is not None:
            yield ref


def verify_shape(glyph: dict, char: str) -> bool:
    """Whether `char` is consistent with the glyph's shape and metrics.

    The gates reject a proposal the glyph cannot be -- "=" for a plus, an em
    dash for a half-width bar, "_" for anything on the baseline. They do not
    adjudicate within a family the shape genuinely underdetermines.
    """
    if len(char) != 1:
        return False
    threshold = IOU_ALNUM if char.isalnum() else IOU_OTHER
    a = _shape_grid(glyph)

    def ratio(x, y):
        return max(x, RATIO_FLOOR) / max(y, RATIO_FLOOR)

    def best_iou(candidate: str) -> float:
        best = 0.0
        for ref in _reference_rasters(candidate):
            b = _shape_grid(ref)
            best = max(best, len(a & b) / len(a | b))
        return best

    passed = False
    proposal_iou = 0.0
    for ref in _reference_rasters(char):
        b = _shape_grid(ref)
        iou = len(a & b) / len(a | b)
        proposal_iou = max(proposal_iou, iou)
        if (
            iou >= threshold
            and RATIO_LO <= ratio(glyph["width"], ref["width"]) <= RATIO_HI
            and RATIO_LO <= ratio(glyph["height"], ref["height"]) <= RATIO_HI
            and RATIO_LO <= ratio(glyph["advance"], ref["advance"]) <= RATIO_HI
            and abs(glyph["centre"] - ref["centre"]) <= CENTRE_TOL
        ):
            passed = True
    if not passed:
        return False
    if char.isalnum():
        # The tournament: no other letterform may fit this glyph clearly
        # better than the proposal does.
        for rival in ALNUM_REPERTOIRE:
            if rival == char:
                continue
            if best_iou(rival) > proposal_iou + TOURNAMENT_MARGIN:
                return False
    return True


# ---------------------------------------------------------------------------
# The model's proposal (rung 2). Module-level so tests can substitute it.
# ---------------------------------------------------------------------------

PROPOSAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["character"],
    "properties": {
        "character": {
            "type": "string",
            "description": (
                "The single Unicode character this glyph is, or an empty "
                "string if it is not a recognisable character."
            ),
        },
    },
}

PROPOSAL_INSTRUCTIONS = """\
You identify one glyph rasterised from a font embedded in a PDF. The image
shows a single character drawn in black, sitting on its baseline. Answer with
that one Unicode character -- the plain character itself, not a name or code.
When the shape fits several look-alike characters (a short bar could be a
hyphen, minus or en dash; a circle could be "o", "O" or "0"), answer with the
form most common in ordinary text -- the plain ASCII one where it exists.
If the shape is not a recognisable character at all, answer with an empty
string.
"""


def propose_character(png: bytes, settings=SETTINGS) -> str | None:
    """Ask the model which character a glyph image is. None on any failure."""
    if not settings.can_infer:
        return None
    data = chat_json(
        messages=[
            {"role": "system", "content": PROPOSAL_INSTRUCTIONS},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/png;base64,"
                            + base64.b64encode(png).decode("ascii")
                        },
                    }
                ],
            },
        ],
        schema=PROPOSAL_SCHEMA,
        schema_name="glyph_identity",
        max_tokens=500,
        settings=settings,
    )
    if data is None:
        return None
    answer = str(data.get("character", "")).strip()
    if len(answer) != 1:
        return None
    code = ord(answer)
    if code < 0x20 or code == 0xFFFD or 0xE000 <= code <= 0xF8FF:
        return None  # a control, placeholder or private-use "answer" is none
    return answer


# ---------------------------------------------------------------------------
# Per-document resolver
# ---------------------------------------------------------------------------


def _agl_char(glyph_name: str) -> str | None:
    """The character a glyph *name* states, via Adobe's published glyph list."""
    from fontTools import agl

    try:
        text = agl.toUnicode(glyph_name)
    except Exception:
        return None
    return text if len(text) == 1 else None


class Resolver:
    """Identifies unknown glyphs of one document, caching per font."""

    def __init__(self, doc: "fitz.Document"):
        self.doc = doc
        self._fonts: dict[str, tuple | None] = {}  # clean name -> (tt, digest)
        self._answers: dict[tuple[str, int], tuple[str | None, str]] = {}
        self.model_calls = 0
        self._disk: dict | None = None
        import threading

        self._lock = threading.Lock()

    # -- fonts --------------------------------------------------------------

    def _font(self, fontname: str, pageno: int):
        with _FONT_LOCK:
            return self._font_locked(fontname, pageno)

    def _font_locked(self, fontname: str, pageno: int):
        key = clean_font_name(fontname)
        if key in self._fonts:
            return self._fonts[key]
        entry = None
        try:
            from fontTools.ttLib import TTFont

            for xref, *_rest in [
                f for f in self.doc.get_page_fonts(pageno)
                if clean_font_name(f[3]) == key
            ]:
                buf = self.doc.extract_font(xref)[3]
                if not buf:
                    continue
                import io

                tt = TTFont(io.BytesIO(buf), fontNumber=0, lazy=True)
                entry = (tt, hashlib.sha1(buf).hexdigest())
                break
        except Exception:
            entry = None
        self._fonts[key] = entry
        return entry

    # -- rung 1: the font's own tables --------------------------------------

    def deterministic(self, tt, gid: int) -> str | None:
        with _FONT_LOCK:
            return self._deterministic(tt, gid)

    def _deterministic(self, tt, gid: int) -> str | None:
        try:
            name = tt.getGlyphName(gid)
        except Exception:
            return None
        # The font's cmap, inverted: the character the font itself routes to
        # this glyph.
        try:
            for code, glyph_name in tt.getBestCmap().items():
                if glyph_name == name and code >= 0x20 and code != 0xFFFD:
                    return chr(code)
        except Exception:
            pass
        # The glyph's name, when the producer kept a meaningful one.
        if not name.startswith(("glyph", "cid", "gid")):
            char = _agl_char(name.split(".")[0])  # "hyphen.case" names hyphen
            if char and ord(char) >= 0x20:
                return char
        return None

    # -- disk cache for model answers ---------------------------------------

    def _cache(self) -> dict:
        if self._disk is None:
            try:
                self._disk = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            except Exception:
                self._disk = {}
        return self._disk

    def _cache_put(self, key: str, char: str) -> None:
        cache = self._cache()
        cache[key] = char
        try:
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CACHE_PATH.write_text(
                json.dumps(cache, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass

    # -- the ladder ----------------------------------------------------------

    def identify(
        self, fontname: str, gid: int, pageno: int, allow_inference: bool,
        settings=SETTINGS,
    ) -> tuple[str | None, str]:
        """(character, how) for one glyph; (None, reason) when unrecovered."""
        key = (clean_font_name(fontname), gid)
        if key in self._answers:
            return self._answers[key]
        answer = self._identify(fontname, gid, pageno, allow_inference, settings)
        self._answers[key] = answer
        return answer

    def _identify(self, fontname, gid, pageno, allow_inference, settings):
        entry = self._font(fontname, pageno)
        if entry is None:
            return None, "font unreadable"
        tt, digest = entry

        char = self.deterministic(tt, gid)
        if char is not None:
            return char, "font-tables"

        cache_key = f"{digest}:{gid}"
        cached = self._cache().get(cache_key)
        if isinstance(cached, str) and len(cached) == 1:
            return cached, "model"

        with _FONT_LOCK:
            glyph = _raster_locked(tt, tt.getGlyphName(gid))
        if glyph is None:
            # A glyph that draws nothing and still advances is whitespace by
            # construction -- there is nothing else an inkless advance can
            # display as. Cambridge exam papers write their word gaps this
            # way. A zero-advance blank stays an unknown artifact.
            with _FONT_LOCK:
                try:
                    name = tt.getGlyphName(gid)
                    advance = tt["hmtx"][name][0] / tt["head"].unitsPerEm
                except Exception:
                    advance = 0.0
            if advance > BLANK_ADVANCE:
                return " ", "font-tables"
            return None, "blank glyph"

        if not (allow_inference and settings.can_infer):
            return None, "model-needed"
        with self._lock:
            if self.model_calls >= MAX_MODEL_CALLS:
                return None, "model-budget"
            self.model_calls += 1
        proposal = propose_character(glyph["png"], settings)
        if proposal is None:
            return None, "model-declined"
        # The closed loop: an unverified proposal is a guess, and a guess is
        # not allowed to become the document (SR-1). The proposal's look-alike
        # siblings are measured under the same gates before giving up.
        family = next((f for f in FAMILIES if proposal in f), proposal)
        for candidate in family:
            if verify_shape(glyph, candidate):
                with self._lock:
                    self._cache_put(cache_key, candidate)
                return candidate, "model"
        return None, "model-rejected"


def _resolver(doc: "fitz.Document") -> Resolver:
    resolver = getattr(doc, "_switch_glyph_resolver", None)
    if resolver is None:
        resolver = Resolver(doc)
        try:
            doc._switch_glyph_resolver = resolver
        except Exception:
            pass
    return resolver


# ---------------------------------------------------------------------------
# Recovery over captured runs
# ---------------------------------------------------------------------------


@dataclass
class Recovery:
    runs: list[Run]
    from_tables: int = 0
    from_model: int = 0
    unresolved: int = 0
    model_wanted: bool = False  # a model could have been asked and was not
    model_calls: int = 0
    notes: list[str] = field(default_factory=list)


def _page_unknowns(page) -> list[tuple[str, int, tuple]]:
    """Every unknown glyph the page draws: (font, gid, displayed bbox)."""
    matrix = page.rotation_matrix if page.rotation else None
    out = []
    try:
        trace = page.get_texttrace()
    except Exception:
        return out
    for span in trace:
        fontname = span.get("font", "")
        for ch in span.get("chars", ()):
            if ch[0] in (0xFFFD, 0x0000):
                rect = fitz.Rect(ch[3])
                if matrix is not None:
                    rect = rect * matrix
                    rect.normalize()
                out.append((fontname, ch[1], (rect.x0, rect.y0, rect.x1, rect.y1)))
    return out


def recover(
    doc: "fitz.Document",
    pageno: int,
    runs: list[Run],
    allow_inference: bool = False,
    settings=SETTINGS,
) -> Recovery:
    """Replace unknown-character placeholders in `runs` with what the glyphs are.

    Returns new Run objects; the incoming list -- which aliases the page index's
    own runs -- is never mutated.
    """
    if not any(u in r.text for r in runs for u in UNKNOWN_CHARS):
        return Recovery(runs)

    unknowns = _page_unknowns(doc[pageno])
    resolver = _resolver(doc)
    calls_before = resolver.model_calls
    out: list[Run] = []
    rec = Recovery(out)
    claimed: set[int] = set()

    # First pass: pair each run's unknown characters with the glyphs the page
    # drew inside that run's box. The glyphs this run drew are the trace boxes
    # whose centre falls inside the run's own box; left-to-right glyph order
    # matches character order -- these documents are LTR, and the trace and the
    # text come from the same content stream.
    pairings: list[tuple[Run, list | None]] = []
    for run in runs:
        count = sum(run.text.count(u) for u in UNKNOWN_CHARS)
        if not count:
            pairings.append((run, None))
            continue
        mine = [
            (i, u) for i, u in enumerate(unknowns)
            if i not in claimed
            and run.x0 - 2 <= (u[2][0] + u[2][2]) / 2 <= run.x1 + 2
            and run.y0 - 2 <= (u[2][1] + u[2][3]) / 2 <= run.y1 + 2
        ]
        if len(mine) != count:
            # The pairing is uncertain, so nothing is rewritten (SR-1).
            rec.unresolved += count
            rec.notes.append(
                f"page {pageno + 1}: {count} unknown character(s) could not be "
                "paired with their glyphs"
            )
            pairings.append((run, None))
            continue
        mine.sort(key=lambda iu: iu[1][2][0])
        for i, _ in mine:
            claimed.add(i)
        pairings.append((run, [u for _, u in mine]))

    # Identify each distinct glyph once, concurrently: a model round trip costs
    # seconds, and paying it four times in sequence quadruples the wait for no
    # more information.
    distinct = {
        (fontname, gid)
        for _, mine in pairings
        if mine
        for fontname, gid, _ in mine
    }
    if len(distinct) > 1 and allow_inference and settings.can_infer:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(4, len(distinct))) as pool:
            list(
                pool.map(
                    lambda key: resolver.identify(
                        key[0], key[1], pageno, allow_inference, settings
                    ),
                    distinct,
                )
            )

    for run, mine in pairings:
        if not mine:
            out.append(run)
            continue
        pieces = []
        n = 0
        for ch in run.text:
            if ch in UNKNOWN_CHARS:
                fontname, gid, _ = mine[n]
                n += 1
                char, how = resolver.identify(
                    fontname, gid, pageno, allow_inference, settings
                )
                if char is not None:
                    pieces.append(char)
                    if how == "font-tables":
                        rec.from_tables += 1
                    else:
                        rec.from_model += 1
                else:
                    pieces.append(ch)
                    rec.unresolved += 1
                    if how == "model-needed":
                        rec.model_wanted = True
            else:
                pieces.append(ch)
        text = "".join(pieces)
        out.append(run if text == run.text else replace(run, text=text))

    rec.model_calls = resolver.model_calls - calls_before
    return rec
