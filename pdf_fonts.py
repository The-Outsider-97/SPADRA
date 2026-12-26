"""The fonts a PDF export embeds: which font file stands for Arial, Times New Roman or Courier New on this computer, which other one has a character those lack, and the part of
each that has to travel inside the PDF.

A sheet names its fonts the way the screen does. On Windows and macOS the real ones are installed; on Linux the Liberation fonts have exactly the same widths. When a character
is not in the named font (a Greek letter is; a Chinese one is not) it is taken from the next font that has it: the system's own wide-coverage fonts, then the licensed fonts SLAI ships
(``src/utils/doc/_font_catalog.py``, the shared catalogue; nothing is added to it here). A font whose maker does not allow embedding is never embedded.

``fontTools`` (one of SLAI's document dependencies) reads and cuts the fonts and ``uharfbuzz`` (likewise) joins and orders letters in scripts that need it. Without fontTools nothing
can be embedded, :func:`available` says so, and the writer goes back to naming the standard PDF fonts, with a warning on the sheet."""
from __future__ import annotations

import io
import os
import sys
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

__all__ = ["Face", "Glyph", "available", "find", "runs", "needs_shaping"]

_STYLES = {(False, False): 0, (True, False): 1, (False, True): 2, (True, True): 3}
# regular, bold, italic, bold italic: Windows / macOS / Linux file names. All are the named font or have exactly its widths.
_FILES = {
    "helvetica": (("arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf", "Arimo-Regular.ttf"), ("arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf", "Arimo-Bold.ttf"),
                  ("ariali.ttf", "Arial Italic.ttf", "LiberationSans-Italic.ttf", "Arimo-Italic.ttf"), ("arialbi.ttf", "Arial Bold Italic.ttf", "LiberationSans-BoldItalic.ttf", "Arimo-BoldItalic.ttf")),
    "times": (("times.ttf", "Times New Roman.ttf", "LiberationSerif-Regular.ttf", "Tinos-Regular.ttf"), ("timesbd.ttf", "Times New Roman Bold.ttf", "LiberationSerif-Bold.ttf", "Tinos-Bold.ttf"),
              ("timesi.ttf", "Times New Roman Italic.ttf", "LiberationSerif-Italic.ttf", "Tinos-Italic.ttf"), ("timesbi.ttf", "Times New Roman Bold Italic.ttf", "LiberationSerif-BoldItalic.ttf", "Tinos-BoldItalic.ttf")),
    "courier": (("cour.ttf", "Courier New.ttf", "LiberationMono-Regular.ttf", "Cousine-Regular.ttf"), ("courbd.ttf", "Courier New Bold.ttf", "LiberationMono-Bold.ttf", "Cousine-Bold.ttf"),
                ("couri.ttf", "Courier New Italic.ttf", "LiberationMono-Italic.ttf", "Cousine-Italic.ttf"), ("courbi.ttf", "Courier New Bold Italic.ttf", "LiberationMono-BoldItalic.ttf", "Cousine-BoldItalic.ttf")),
}
# Fonts with many characters, asked in this order for one the named font lacks (bold first when the text is bold).
_WIDE_BOLD = ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf", "msyhbd.ttc", "malgunbd.ttf", "NirmalaB.ttf", "FreeSansBold.ttf")
_WIDE = ("segoeui.ttf", "seguisym.ttf", "Arial Unicode.ttf", "DejaVuSans.ttf", "NotoSans-Regular.ttf", "msyh.ttc", "msgothic.ttc", "simsun.ttc", "malgun.ttf", "Nirmala.ttf", "Nirmala.ttc",
         "LeelawUI.ttf", "ebrima.ttf", "Apple Symbols.ttf", "FreeSans.ttf", "FreeSerif.ttf", "wqy-zenhei.ttc", "wqy-microhei.ttc", "DroidSansFallbackFull.ttf", "ipagp.ttf", "ipag.ttf")
MAX_FONT_BYTES = 60_000_000


def available() -> bool:
    try:
        import fontTools.subset                                              # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def _installed() -> dict[str, Path]:
    """Every TrueType file in this system's font folders, by lower-case file name (the first folder that has a name wins)."""
    home = Path.home()
    if sys.platform == "win32":
        folders = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts", Path(os.environ.get("LOCALAPPDATA", str(home / "AppData/Local"))) / "Microsoft/Windows/Fonts"]
    elif sys.platform == "darwin":
        folders = [Path("/System/Library/Fonts/Supplemental"), Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    else:
        folders = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), home / ".local/share/fonts", home / ".fonts"]
    out: dict[str, Path] = {}
    for folder in folders:
        for root, _dirs, names in os.walk(folder):
            for name in names:
                if name.lower().endswith((".ttf", ".ttc")):
                    out.setdefault(name.lower(), Path(root) / name)
    return out


@dataclass(eq=False)
class Face:
    """One font file this export may embed, with what it takes to place its glyphs."""
    path: Path
    font: Any
    cmap: dict[int, str]
    units: int
    _hb: Any = field(default=None, repr=False)

    @property
    def name(self) -> str:
        found = self.font["name"].getDebugName(6) or self.path.stem
        return "".join(c for c in found if c.isalnum() or c in "-_")[:60] or "Font"

    def advance(self, glyph: str) -> float:
        """Advance width in thousandths of the type size."""
        return self.font["hmtx"][glyph][0] * 1000.0 / self.units

    def gid(self, glyph: str) -> int:
        return self.font.getGlyphID(glyph)

    def subset(self, glyphs: set[int]) -> bytes:
        """The font with only these glyphs (and .notdef), keeping their numbers. The same input always gives the same bytes."""
        from fontTools import subset
        options = subset.Options()
        options.retain_gids, options.notdef_outline, options.recalc_timestamp, options.glyph_names, options.hinting = True, True, False, False, True
        options.layout_features, options.name_IDs, options.legacy_cmap = [], [1, 2, 4, 6], True
        options.drop_tables += ["GSUB", "GPOS", "GDEF", "DSIG", "FFTM", "meta", "STAT", "kern", "morx", "feat", "LTSH", "VDMX", "hdmx", "PCLT", "gasp", "BASE", "JSTF", "MATH", "MERG", "BDF "]
        font = _load(self.path)
        tool = subset.Subsetter(options)
        tool.populate(gids=sorted(glyphs | {0}))
        tool.subset(font)
        out = io.BytesIO()
        font.flavor = None
        font.save(out, reorderTables=True)
        return out.getvalue()


@dataclass(frozen=True)
class Glyph:
    gid: int
    text: str                       # the characters it stands for (what copying or searching the PDF finds); "" for a second glyph of the same characters
    advance: float                  # thousandths of the type size, to the next glyph
    dx: float = 0.0
    dy: float = 0.0


def _load(path: Path) -> Any:
    from fontTools.ttLib import TTFont
    return TTFont(path, fontNumber=0, lazy=True, recalcTimestamp=False)


@lru_cache(maxsize=64)
def _face(path: Path) -> Face | None:
    """The font, or None when it cannot be read, has no TrueType outlines, or may not be embedded or cut down."""
    try:
        if path.stat().st_size > MAX_FONT_BYTES:
            return None
        font = _load(path)
        if "glyf" not in font or "OS/2" not in font or font["OS/2"].fsType & 0x0302:       # restricted licence, no subsetting, bitmaps only
            return None
        return Face(path, font, font.getBestCmap() or {}, int(font["head"].unitsPerEm))
    except Exception:                                                         # noqa: BLE001 - a damaged font file is simply not used
        return None


@lru_cache(maxsize=16)
def find(family: str, bold: bool, italic: bool) -> Face | None:
    """The installed font that stands for a base-14 family in this style, or None when this computer has none."""
    if not available() or family not in _FILES:
        return None
    installed = _installed()
    for name in _FILES[family][_STYLES[(bool(bold), bool(italic))]]:
        path = installed.get(name.lower())
        face = _face(path) if path else None
        if face:
            return face
    return None


def _others(bold: bool) -> Iterator[Face]:
    installed = _installed()
    for name in (*(_WIDE_BOLD if bold else ()), *_WIDE):
        path = installed.get(name.lower())
        face = _face(path) if path else None
        if face:
            yield face
    for path in _bundled(bold):
        face = _face(path)
        if face:
            yield face


@lru_cache(maxsize=2)
def _bundled(bold: bool) -> tuple[Path, ...]:
    """SLAI's licensed document fonts, the upright ones nearest in weight first."""
    try:
        from src.utils.doc._font_catalog import discover_fonts
    except ImportError:                                                       # SPADRA without a SLAI checkout
        return ()
    faces = [f for f in discover_fonts() if f.format == "truetype" and not f.variable_axes]
    return tuple(f.path for f in sorted(faces, key=lambda f: (f.italic, abs(f.weight - (700 if bold else 400)), -f.coverage_count, f.id)))


@lru_cache(maxsize=4096)
def _other_face(code: int, bold: bool) -> Face | None:
    return next((f for f in _others(bold) if code in f.cmap), None)


def needs_shaping(text: str) -> bool:
    """Whether letters join, stack or run right to left, so that placing one glyph per character would be wrong."""
    return any(unicodedata.bidirectional(c) in ("R", "AL", "AN") or unicodedata.combining(c) or 0x0900 <= ord(c) <= 0x109F or 0x1780 <= ord(c) <= 0x17FF for c in text)


def _mixed(text: str) -> bool:
    kinds = {unicodedata.bidirectional(c) for c in text}
    return bool(kinds & {"R", "AL"}) and bool(kinds & {"L", "EN"})


def runs(text: str, family: str, bold: bool, italic: bool) -> tuple[list[tuple[Face, list[Glyph]]] | None, list[str], list[str]]:
    """``text`` as runs of glyphs, each in one font: the named one wherever it has the character. Returns ``(runs, missing characters, notes)``; runs is None when the named font is not
    on this computer. A character no font here has is listed as missing and set as the named font's question mark, as before."""
    base = find(family, bold, italic)
    if base is None:
        return None, [], []
    text = unicodedata.normalize("NFC", text)
    missing: list[str] = []
    pieces: list[tuple[Face, str]] = []
    for ch in text:
        face: Face | None = base if ord(ch) in base.cmap else None
        if face is None and pieces and (unicodedata.combining(ch) or ch in "\u200c\u200d") and ord(ch) in pieces[-1][0].cmap:
            face = pieces[-1][0]
        if face is None and unicodedata.category(ch) in ("Cc", "Cf"):         # a control or joining mark with nothing to draw
            continue
        face = face or _other_face(ord(ch), bold)
        if face is None:
            missing.append(ch)
            face, ch = base, "?"
        if pieces and pieces[-1][0] is face:
            pieces[-1] = (face, pieces[-1][1] + ch)
        else:
            pieces.append((face, ch))
    notes = []
    if _mixed(text):
        notes.append(f"'{text[:30]}' mixes left-to-right and right-to-left writing; check the order of its parts")
    out = []
    for face, piece in pieces:
        if needs_shaping(piece):
            shaped = _shape(face, piece)
            if shaped is not None:
                out.append((face, shaped))
                continue
            notes.append(f"'{text[:30]}' is in a script whose letters join or change order, which needs the Python package uharfbuzz")
        out.append((face, [Glyph(face.gid(g), c, face.advance(g)) for c in piece for g in (face.cmap[ord(c)],)]))
    return out, missing, notes


def _shape(face: Face, text: str) -> list[Glyph] | None:
    """The glyphs in the order they are drawn, joined and stacked by HarfBuzz; None when it is not installed."""
    try:
        import uharfbuzz as hb
    except ImportError:
        return None
    if face._hb is None:
        face._hb = hb.Font(hb.Face(face.path.read_bytes(), 0))
    buffer = hb.Buffer()
    buffer.add_str(text)
    buffer.guess_segment_properties()
    hb.shape(face._hb, buffer)
    k = 1000.0 / face.units
    starts = sorted({i.cluster for i in buffer.glyph_infos})
    ends = dict(zip(starts, [*starts[1:], len(text)]))
    out, seen = [], set()
    for info, pos in zip(buffer.glyph_infos, buffer.glyph_positions):
        first = info.cluster not in seen
        seen.add(info.cluster)
        out.append(Glyph(info.codepoint, text[info.cluster:ends[info.cluster]] if first else "", pos.x_advance * k, pos.x_offset * k, pos.y_offset * k))
    return out
