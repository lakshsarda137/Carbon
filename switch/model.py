"""Core data model: text runs, font analysis, and normalisation for matching.

A `Run` is the atomic unit of captured evidence: a maximal stretch of characters
sharing one typeface, size and colour, together with where it sat on the page.
Everything downstream -- reflow, table detection, emission -- is a regrouping of
runs. No stage is ever allowed to alter `Run.text` (SR-1).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Font analysis
#
# PDF carries emphasis only as a distinct embedded font resource (C4). Recovering
# "is this bold" therefore means interrogating the font, and font naming differs
# per producing toolchain (A2). Two independent signals are used: the descriptor
# flags MuPDF derives, and the font's own name.
# ---------------------------------------------------------------------------

FLAG_SUPERSCRIPT = 1 << 0
FLAG_ITALIC = 1 << 1
FLAG_SERIF = 1 << 2
FLAG_MONO = 1 << 3
FLAG_BOLD = 1 << 4

# Subset fonts are named like "ABCDEF+Times-Bold"; the tag carries no meaning.
_SUBSET_TAG = re.compile(r"^[A-Z]{6}\+")

# Ordered longest-first so "extrabold" is not shadowed by "bold".
_BOLD_WORDS = re.compile(
    r"(extrabold|ultrabold|semibold|demibold|blackitalic|extrablack|"
    r"bold|black|heavy|demi|ultra)",
    re.I,
)
# Named weights, so one face of a family can be compared against another.
# Emphasis is *relative*: a page setting its labels in Roboto-Regular and its
# values in Roboto-Medium is a page with bold values, but a page set in
# Roboto-Medium throughout is not bold anywhere. Neither the descriptor flags
# nor the name alone can tell those apart -- only the other weights on the page.
_WEIGHT_WORDS = (
    ("extrablack", 950), ("ultrablack", 950),
    ("extrabold", 800), ("ultrabold", 800),
    ("semibold", 600), ("demibold", 600), ("demi", 600),
    ("extralight", 200), ("ultralight", 200),
    ("hairline", 100), ("thin", 100), ("light", 300),
    ("regular", 400), ("normal", 400), ("book", 400), ("roman", 400),
    ("medium", 500), ("bold", 700), ("heavy", 900), ("black", 900),
    ("ultra", 800),
)

_ITALIC_WORDS = re.compile(r"(italic|oblique|slanted|kursiv)", re.I)
_SERIF_WORDS = re.compile(
    r"(times|georgia|garamond|baskerville|caslon|minion|serif|roman|"
    r"palatino|book|cambria|charter|utopia)",
    re.I,
)
# `mono(?!type)`: Monotype is a foundry, not a pitch. NimbusMonL is the
# Courier clone every TeX-built handout sets its code in, and CMTT is Computer
# Modern Typewriter; neither says "mono" and MuPDF's fixed-pitch flag is unset
# on both, so the bomb-lab handout's `gdb` and `objdump -t` arrived in Times.
_MONO_WORDS = re.compile(
    r"(mono(?!type)|courier|consolas|menlo|monaco|inconsolata|typewriter|"
    r"nimbusmon|cmtt|texgyrecursor|lucidaconsole|sourcecode|firacode|"
    r"lettergothic|ocr[ab])",
    re.I,
)

# Numeric weights, e.g. "Roboto-700" or "SourceSansPro600".
_NUM_WEIGHT = re.compile(r"(?<!\d)([1-9]00)(?!\d)")

# Foundry and packaging suffixes, which one weight of a family carries and
# another does not: Word names the same face "TimesNewRomanPSMT" in roman and
# "TimesNewRomanPS-BoldMT" in bold. Left in place, the two read as different
# families -- and a wrapped line that happens to begin on an emphasised word then
# looks like a change of typeface and is split off into its own paragraph.
_FOUNDRY_SUFFIX = re.compile(r"(MT|PS|Std|Pro|LT|BT|EF|ITC)$")


def clean_font_name(name: str) -> str:
    """Strip the subset tag from a raw PDF font name."""
    return _SUBSET_TAG.sub("", name or "")


def strip_foundry(name: str) -> str:
    """Remove trailing foundry tags, repeatedly.

    "TimesNewRomanPSMT" -> "TimesNewRoman", so it meets "TimesNewRomanPS-BoldMT"
    coming the other way. One pass is not enough: the tags stack.
    """
    previous = None
    while previous != name:
        previous = name
        name = _FOUNDRY_SUFFIX.sub("", name)
    return name


def font_family(name: str) -> str:
    """Reduce a font name to its family, dropping style suffixes.

    "ABCDEF+Times-BoldItalic" -> "times". Used to group variants of one family so
    that emphasis can be judged relative to the family's own regular weight.
    """
    base = clean_font_name(name)
    base = re.split(r"[-,_]", base)[0]
    base = _BOLD_WORDS.sub("", base)
    base = _ITALIC_WORDS.sub("", base)
    base = _NUM_WEIGHT.sub("", base)
    base = strip_foundry(base)
    return re.sub(r"[^a-z0-9]", "", base.lower())


def analyse_font(name: str, flags: int) -> dict:
    """Derive style booleans from a font name and MuPDF's descriptor flags.

    Either signal alone is unreliable: flags are absent when a producer omits the
    descriptor, and names are absent when a font is fully embedded and renamed.
    The union of the two is what the acceptance criterion A2 actually needs.
    """
    clean = clean_font_name(name)

    bold = bool(flags & FLAG_BOLD) or bool(_BOLD_WORDS.search(clean))
    if not bold:
        m = _NUM_WEIGHT.search(clean)
        if m and int(m.group(1)) >= 600:
            bold = True
    # "Semibold"/"Demi" are emphasis in practice even though they are not 700.
    italic = bool(flags & FLAG_ITALIC) or bool(_ITALIC_WORDS.search(clean))
    mono = bool(flags & FLAG_MONO) or bool(_MONO_WORDS.search(clean))
    serif = bool(flags & FLAG_SERIF) or bool(_SERIF_WORDS.search(clean))

    return {
        "bold": bold,
        "weight": font_weight(clean, bold),
        "italic": italic,
        "mono": mono,
        "serif": serif,
        "superscript": bool(flags & FLAG_SUPERSCRIPT),
        "family": font_family(name),
        "name": clean,
    }


def font_weight(clean: str, bold: bool) -> int:
    """The face's weight on the 100-900 scale, from its name.

    Only the name states it -- MuPDF's descriptor carries a single bold bit, so
    Medium, SemiBold and Black all arrive indistinguishable from Regular unless
    the producer happened to set that bit.
    """
    if m := _NUM_WEIGHT.search(clean):
        return int(m.group(1))
    lowered = clean.lower()
    found = [w for word, w in _WEIGHT_WORDS if word in lowered]
    if found:
        return max(found)
    return 700 if bold else 400


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


# A sub- or superscript is always set smaller than the text it rides on -- Word
# and every equation editor use about 0.65 of it. Anything above this is a change
# of size, not a script. Lives here because both readings of a script use it:
# `evidence._reject_false_scripts` applies it to the producer's own flag and
# `structure.script_beside` to the geometry, and the two must not disagree.
SCRIPT_MAX_SIZE_RATIO = 0.85


@dataclass
class Run:
    """One typographically uniform stretch of text at a known place on a page."""

    text: str
    page: int
    bbox: tuple[float, float, float, float]  # x0, y0, x1, y1 in PDF points
    font: str = ""
    family: str = ""
    size: float = 0.0
    bold: bool = False
    # 100-900, read from the face's name. Emphasis is judged against the other
    # weights of the same family on the page, not against an absolute number:
    # Roboto-Medium beside Roboto-Regular is bold, Roboto-Medium alone is not.
    weight: int = 400
    italic: bool = False
    mono: bool = False
    serif: bool = False
    superscript: bool = False
    # PDF has no subscript flag at all, and its superscript flag only fires when
    # the producer set one within a span. A script written as its own positioned
    # line -- which is how every equation editor writes one -- carries neither,
    # so it is recovered from geometry by `structure.script_beside` (C4, FR-4).
    subscript: bool = False
    # PDF has no underline attribute; it is a rule drawn beneath the word, and
    # is recovered from geometry by `evidence.mark_underlines` (C4, FR-4).
    underline: bool = False
    # The address this stretch of text points at, if the page draws a link over
    # it. A PDF link is an annotation with a rectangle, not a property of the
    # text, so this is read back off the geometry by `evidence.attach_links`
    # exactly as underlines are (C4, FR-4). Empty for text that links nowhere.
    link: str = ""
    color: int = 0x000000
    line_no: int = 0  # index of the source line within the page
    origin: str = "pdf"  # evidence layer that supplied this run

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y1(self) -> float:
        return self.bbox[3]

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]

    @property
    def mid_y(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2.0

    def style_key(self) -> tuple:
        """Identity for merging adjacent runs that are typographically identical."""
        return (
            self.family,
            round(self.size, 1),
            self.bold,
            self.italic,
            self.mono,
            self.color,
            self.superscript,
            self.subscript,
            self.underline,
            self.link,
        )


@dataclass
class Line:
    """A visual line: runs sharing a baseline, in reading order."""

    runs: list[Run] = field(default_factory=list)
    page: int = 0

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        xs0 = min(r.x0 for r in self.runs)
        ys0 = min(r.y0 for r in self.runs)
        xs1 = max(r.x1 for r in self.runs)
        ys1 = max(r.y1 for r in self.runs)
        return (xs0, ys0, xs1, ys1)

    @property
    def mid_y(self) -> float:
        box = self.bbox
        return (box[1] + box[3]) / 2.0

    @property
    def size(self) -> float:
        """Dominant point size, weighted by character count."""
        if not self.runs:
            return 0.0
        tally: dict[float, int] = {}
        for r in self.runs:
            tally[round(r.size, 1)] = tally.get(round(r.size, 1), 0) + len(r.text)
        return max(tally.items(), key=lambda kv: kv[1])[0]

    @property
    def all_bold(self) -> bool:
        real = [r for r in self.runs if r.text.strip()]
        return bool(real) and all(r.bold for r in real)


# ---------------------------------------------------------------------------
# Normalisation
#
# The selected text reported by an application and the text extracted from the
# file describe the same glyphs but disagree about whitespace, ligature
# composition and placeholder characters. Matching one against the other requires
# a canonical form -- but only for *locating* the selection. The text that is
# ultimately emitted always comes from the file, never from the normalised form.
# ---------------------------------------------------------------------------

# Characters that carry no textual content and appear inconsistently between
# extractors: object replacement (images), soft hyphen, zero-width marks, BOM.
_INVISIBLE = dict.fromkeys(
    map(ord, "￼­​‌‍﻿⁠"), None
)

_PUNCT_FOLD = {
    ord("‘"): "'", ord("’"): "'", ord("‚"): "'", ord("‛"): "'",
    ord("“"): '"', ord("”"): '"', ord("„"): '"', ord("‟"): '"',
    ord("–"): "-", ord("—"): "-", ord("‒"): "-", ord("−"): "-",
    ord("‐"): "-", ord("‑"): "-",
    ord(" "): " ", ord(" "): " ", ord(" "): " ", ord(" "): " ",
    ord("•"): "*", ord("·"): "*",
    # A ToUnicode gap arrives as U+0000 from one extractor and U+FFFD from
    # another; both mean "the map does not say" and must fold alike, or a
    # selection containing one cannot be located in a file reporting the other.
    0x00: "�",
}


# ---------------------------------------------------------------------------
# Symbol
#
# A Symbol-font glyph reaches an extractor as U+F0xx, a private-use codepoint
# that means "the glyph at 0xxx in whatever font was left behind". Every "<",
# "+", "x" and bullet in a Word equation arrives that way, and outside the font
# it is an empty box.
#
# For most such fonts nothing can be done: a Wingdings codepoint means whichever
# dingbat that face happens to draw, and substituting a character for it would
# change what the document says. **Symbol is the exception.** Its encoding is
# published by Adobe, is the same in every implementation, and every glyph in it
# has a settled Unicode equivalent -- Symbol 0xB4 *is* U+00D7 MULTIPLICATION
# SIGN, not merely something that resembles one. Writing the real character is
# therefore recovering what the document says, not inventing a substitute for
# it, which is why this table exists and no Wingdings table does.
#
# Codes with no Unicode equivalent at all are deliberately absent -- 0xF0, the
# Apple logo, and the two arrow extenders -- so they stay private-use and stay
# reported.
# ---------------------------------------------------------------------------

SYMBOL_TO_UNICODE = {
    0x20: " ", 0x21: "!", 0x22: "∀", 0x23: "#", 0x24: "∃", 0x25: "%",
    0x26: "&", 0x27: "∋", 0x28: "(", 0x29: ")", 0x2A: "∗", 0x2B: "+",
    0x2C: ",", 0x2D: "−", 0x2E: ".", 0x2F: "/",
    0x30: "0", 0x31: "1", 0x32: "2", 0x33: "3", 0x34: "4",
    0x35: "5", 0x36: "6", 0x37: "7", 0x38: "8", 0x39: "9",
    0x3A: ":", 0x3B: ";", 0x3C: "<", 0x3D: "=", 0x3E: ">", 0x3F: "?",
    0x40: "≅",
    0x41: "Α", 0x42: "Β", 0x43: "Χ", 0x44: "Δ", 0x45: "Ε", 0x46: "Φ",
    0x47: "Γ", 0x48: "Η", 0x49: "Ι", 0x4A: "ϑ", 0x4B: "Κ", 0x4C: "Λ",
    0x4D: "Μ", 0x4E: "Ν", 0x4F: "Ο", 0x50: "Π", 0x51: "Θ", 0x52: "Ρ",
    0x53: "Σ", 0x54: "Τ", 0x55: "Υ", 0x56: "ς", 0x57: "Ω", 0x58: "Ξ",
    0x59: "Ψ", 0x5A: "Ζ",
    0x5B: "[", 0x5C: "∴", 0x5D: "]", 0x5E: "⊥", 0x5F: "_", 0x60: "‾",
    0x61: "α", 0x62: "β", 0x63: "χ", 0x64: "δ", 0x65: "ε", 0x66: "φ",
    0x67: "γ", 0x68: "η", 0x69: "ι", 0x6A: "ϕ", 0x6B: "κ", 0x6C: "λ",
    0x6D: "μ", 0x6E: "ν", 0x6F: "ο", 0x70: "π", 0x71: "θ", 0x72: "ρ",
    0x73: "σ", 0x74: "τ", 0x75: "υ", 0x76: "ϖ", 0x77: "ω", 0x78: "ξ",
    0x79: "ψ", 0x7A: "ζ",
    0x7B: "{", 0x7C: "|", 0x7D: "}", 0x7E: "∼",
    0xA0: "€", 0xA1: "ϒ", 0xA2: "′", 0xA3: "≤", 0xA4: "⁄", 0xA5: "∞",
    0xA6: "ƒ", 0xA7: "♣", 0xA8: "♦", 0xA9: "♥", 0xAA: "♠", 0xAB: "↔",
    0xAC: "←", 0xAD: "↑", 0xAE: "→", 0xAF: "↓",
    0xB0: "°", 0xB1: "±", 0xB2: "″", 0xB3: "≥", 0xB4: "×", 0xB5: "∝",
    0xB6: "∂", 0xB7: "•", 0xB8: "÷", 0xB9: "≠", 0xBA: "≡", 0xBB: "≈",
    0xBC: "…", 0xBF: "↵",
    0xC0: "ℵ", 0xC1: "ℑ", 0xC2: "ℜ", 0xC3: "℘", 0xC4: "⊗", 0xC5: "⊕",
    0xC6: "∅", 0xC7: "∩", 0xC8: "∪", 0xC9: "⊃", 0xCA: "⊇", 0xCB: "⊄",
    0xCC: "⊂", 0xCD: "⊆", 0xCE: "∈", 0xCF: "∉",
    0xD0: "∠", 0xD1: "∇", 0xD2: "®", 0xD3: "©", 0xD4: "™", 0xD5: "∏",
    0xD6: "√", 0xD7: "⋅", 0xD8: "¬", 0xD9: "∧", 0xDA: "∨", 0xDB: "⇔",
    0xDC: "⇐", 0xDD: "⇑", 0xDE: "⇒", 0xDF: "⇓",
    0xE0: "◊", 0xE1: "⟨", 0xE2: "®", 0xE3: "©", 0xE4: "™", 0xE5: "∑",
    # The pieces a tall bracket is built from. Unicode has each of them, so a
    # two-line brace arrives as the two halves the document actually drew.
    0xE6: "⎛", 0xE7: "⎜", 0xE8: "⎝", 0xE9: "⎡", 0xEA: "⎢", 0xEB: "⎣",
    0xEC: "⎧", 0xED: "⎨", 0xEE: "⎩", 0xEF: "⎪",
    0xF1: "⟩", 0xF2: "∫", 0xF3: "⌠", 0xF4: "⎮", 0xF5: "⌡",
    0xF6: "⎞", 0xF7: "⎟", 0xF8: "⎠", 0xF9: "⎤", 0xFA: "⎥", 0xFB: "⎦",
    0xFC: "⎫", 0xFD: "⎬", 0xFE: "⎭",
}

# The private-use block Symbol's glyphs land in: 0xF000 + the character code.
SYMBOL_PUA_BASE = 0xF000


def decode_symbol(text: str) -> str:
    """Rewrite Symbol-font private-use codepoints as the characters they are.

    Only sound for text known to be set in Symbol -- Wingdings occupies exactly
    the same codepoints and means something else entirely -- so the caller has to
    establish the face first.
    """
    return "".join(
        SYMBOL_TO_UNICODE.get(ord(c) - SYMBOL_PUA_BASE, c)
        if SYMBOL_PUA_BASE <= ord(c) <= SYMBOL_PUA_BASE + 0xFF
        else c
        for c in text
    )


def is_symbol_font(name: str, family: str = "") -> bool:
    """Whether a face is Adobe Symbol, whose encoding is the published one.

    The family, not a prefix. "SymbolicIcons" begins with the same six letters
    and is a subsetted icon face whose codepoints mean nothing in particular;
    decoding it would rewrite its glyphs as Greek letters. `font_family` is what
    already reduces "ABCDEF+Symbol-Regular" and "SymbolMT" to the one name.
    """
    return (family or font_family(name)) == "symbol"


def fold_char(ch: str) -> str:
    """Canonical form of a single character for matching purposes.

    Returns "" for characters that should be ignored entirely. May return more
    than one character, since NFKC decomposes ligatures ("fi" -> "fi").

    Symbol's private-use codepoints fold to the characters they stand for, so
    that an application reporting the raw U+F0B4 and a decoded run holding a
    real "x" still match. Folding is only ever used to compare two readings of
    the same glyph, so applying the table without knowing the face is safe here
    in a way that rewriting the text would not be: both sides fold alike.
    """
    if ch in "\r\n\t\f\v":
        return ""
    if SYMBOL_PUA_BASE <= ord(ch) <= SYMBOL_PUA_BASE + 0xFF:
        ch = SYMBOL_TO_UNICODE.get(ord(ch) - SYMBOL_PUA_BASE, ch)
    folded = ch.translate(_INVISIBLE)
    if not folded:
        return ""
    folded = folded.translate(_PUNCT_FOLD)
    folded = unicodedata.normalize("NFKC", folded)
    if folded.isspace():
        return ""
    return folded


def fold(text: str) -> str:
    """Canonical, whitespace-free form of a string.

    Whitespace is removed rather than collapsed because PDF word gaps are kerning
    offsets, not space characters (C4): different extractors disagree not just on
    how much whitespace there is but on whether there is any at all.
    """
    return "".join(fold_char(c) for c in text)


def fold_with_map(text: str) -> tuple[str, list[int]]:
    """Fold `text`, returning the folded string and a folded->original index map.

    `index_map[i]` is the offset in `text` of the character that produced
    `folded[i]`, so a match found in folded space can be projected back onto the
    original characters exactly.
    """
    out: list[str] = []
    index_map: list[int] = []
    for i, ch in enumerate(text):
        f = fold_char(ch)
        for sub in f:
            out.append(sub)
            index_map.append(i)
    return "".join(out), index_map
