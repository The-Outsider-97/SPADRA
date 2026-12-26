"""Draws a sheet's SVG onto a PDF page as vector content.

The sheet view paints with a small, known set of SVG features (``svg g rect line circle path text tspan image``, transforms, solid colours, opacity, dashes,
``vector-effect: non-scaling-stroke``). This module understands exactly those and refuses the rest by name, so a drawing is never silently dropped:

* a line weight under ``non-scaling-stroke`` is a width on the page, whatever the drawing's scale: ``stroke-width`` 1 is one CSS pixel (0.2646 mm), which is how
  a browser prints it; every other line weight is in millimetres on the paper;
* text is real text. ``text-anchor`` is honoured with the advance widths of the font (Arial, Times New Roman or Courier New, which have the widths of Helvetica, Times and Courier).
  With ``embed_fonts`` those fonts, and others for the characters they lack, are put inside the PDF (``pdf_fonts``); a character no font has is reported by its code;
* a picture is placed stretched into its box (``preserveAspectRatio="none"``), as the sheet places a 3D snapshot;
* ``Colour modes``: *colour* keeps every colour, *greyscale* turns each into its luminance, *monochrome* prints lines and text black and fills as greys (white stays white).

Warnings (an attribute that was ignored, a character the font cannot show) are returned; an element that cannot be drawn raises ``SvgUnsupported``."""
from __future__ import annotations

import base64
import binascii
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from typing import Any

from . import pdf_fonts as PF
from . import pdfwrite as W

SVG = "{http://www.w3.org/2000/svg}"
PX_MM = 25.4 / 96.0                                         # one CSS pixel on the page
MAX_SVG_BYTES = 40 * 1024 * 1024
MAX_DEPTH = 64
NAMED = {"black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "grey": (128, 128, 128), "gray": (128, 128, 128), "blue": (0, 0, 255), "green": (0, 128, 0)}
COLOUR_MODES = ("colour", "greyscale", "monochrome")
SKIPPED = {"title", "desc", "metadata", "defs"}
DRAWN = {"g", "rect", "line", "polyline", "polygon", "circle", "ellipse", "path", "text", "tspan", "image"}


class SvgUnsupported(ValueError):
    """The sheet contains something the PDF writer cannot reproduce faithfully."""


Matrix = tuple[float, float, float, float, float, float]
IDENT: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mul(m: Matrix, n: Matrix) -> Matrix:
    """m then n applied to a point as in SVG: the point is first transformed by n, then by m (``m·n``)."""
    return (m[0] * n[0] + m[2] * n[1], m[1] * n[0] + m[3] * n[1], m[0] * n[2] + m[2] * n[3], m[1] * n[2] + m[3] * n[3],
            m[0] * n[4] + m[2] * n[5] + m[4], m[1] * n[4] + m[3] * n[5] + m[5])


def apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_TRANSFORM = re.compile(r"\s*(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)\s*,?")


def parse_transform(value: str) -> Matrix:
    m, pos = IDENT, 0
    value = value.strip()
    while pos < len(value):
        hit = _TRANSFORM.match(value, pos)
        if not hit:
            raise SvgUnsupported(f"The transform '{value}' cannot be read")
        pos = hit.end()
        kind, args = hit.group(1), [float(x) for x in re.findall(_NUM, hit.group(2))]
        try:
            if kind == "matrix":
                t: Matrix = (args[0], args[1], args[2], args[3], args[4], args[5])
            elif kind == "translate":
                t = (1.0, 0.0, 0.0, 1.0, args[0], args[1] if len(args) > 1 else 0.0)
            elif kind == "scale":
                t = (args[0], 0.0, 0.0, args[1] if len(args) > 1 else args[0], 0.0, 0.0)
            elif kind == "rotate":
                a = math.radians(args[0])
                c, s = math.cos(a), math.sin(a)
                t = (c, s, -s, c, 0.0, 0.0)
                if len(args) >= 3:
                    t = mul(mul((1.0, 0.0, 0.0, 1.0, args[1], args[2]), t), (1.0, 0.0, 0.0, 1.0, -args[1], -args[2]))
            elif kind == "skewX":
                t = (1.0, 0.0, math.tan(math.radians(args[0])), 1.0, 0.0, 0.0)
            else:
                t = (1.0, math.tan(math.radians(args[0])), 0.0, 1.0, 0.0, 0.0)
        except IndexError:
            raise SvgUnsupported(f"The transform '{value}' is missing numbers") from None
        m = mul(m, t)
    return m


def parse_colour(value: str) -> tuple[int, int, int] | None:
    """(r, g, b) of a CSS colour, or None for ``none`` / ``transparent``."""
    v = value.strip().lower()
    if v in ("none", "transparent", ""):
        return None
    if v in NAMED:
        return NAMED[v]
    if v.startswith("#"):
        h = v[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h[:3])
        if len(h) in (6, 8) and re.fullmatch(r"[0-9a-f]+", h):
            return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    hit = re.fullmatch(r"rgba?\(\s*([^)]*)\)", v)
    if hit:
        parts = [p for p in re.split(r"[\s,/]+", hit.group(1)) if p]
        if len(parts) >= 3:
            vals = [float(p[:-1]) * 2.55 if p.endswith("%") else float(p) for p in parts[:3]]
            return tuple(max(0, min(255, round(x))) for x in vals)             # type: ignore[return-value]
    raise SvgUnsupported(f"The colour '{value}' is not supported")


def _length(value: str | None, default: float = 0.0, whole: float = 0.0) -> float:
    """A number with an optional unit, in millimetres for physical units and user units for none."""
    if value is None or value == "":
        return default
    hit = re.fullmatch(rf"\s*({_NUM})\s*(mm|cm|in|pt|pc|px|%)?\s*", value)
    if not hit:
        raise SvgUnsupported(f"The length '{value}' cannot be read")
    n, unit = float(hit.group(1)), hit.group(2)
    return n * {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": PX_MM, None: 1.0}[unit] if unit != "%" else n * whole / 100.0


@dataclass(frozen=True)
class Style:
    fill: tuple[int, int, int] | None = (0, 0, 0)
    stroke: tuple[int, int, int] | None = None
    stroke_width: float = 1.0
    dash: tuple[float, ...] = ()
    cap: int = 0
    join: int = 0
    fill_opacity: float = 1.0
    stroke_opacity: float = 1.0
    opacity: float = 1.0
    evenodd: bool = False
    non_scaling: bool = False
    size: float = 16.0
    bold: bool = False
    italic: bool = False
    anchor: str = "start"
    family: str = "helvetica"


_PRESENTATION = {"fill", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap", "stroke-linejoin", "fill-opacity", "stroke-opacity", "opacity", "fill-rule",
                 "vector-effect", "font-size", "font-weight", "font-style", "font-family", "text-anchor", "stroke-dashoffset", "stroke-miterlimit", "pointer-events",
                 "cursor", "dominant-baseline", "class", "data-viewport", "role", "aria-label", "stroke-opacity"}


def _declared(el: ET.Element) -> dict[str, str]:
    out = {k: v for k, v in el.attrib.items() if k in _PRESENTATION}
    for decl in el.attrib.get("style", "").split(";"):
        if ":" in decl:
            k, _, v = decl.partition(":")
            out[k.strip()] = v.strip()
    return out


def _derive(base: Style, el: ET.Element, warnings: list[str]) -> Style:
    d = _declared(el)
    s = base
    if "fill" in d:
        s = replace(s, fill=parse_colour(d["fill"]))
    if "stroke" in d:
        s = replace(s, stroke=parse_colour(d["stroke"]))
    if "stroke-width" in d:
        s = replace(s, stroke_width=_length(d["stroke-width"], 1.0))
    if "stroke-dasharray" in d:
        raw = d["stroke-dasharray"].strip()
        dash = () if raw in ("", "none") else tuple(float(x) for x in re.findall(_NUM, raw))
        s = replace(s, dash=dash if sum(dash) > 0 else ())
    if "stroke-linecap" in d:
        s = replace(s, cap={"butt": 0, "round": 1, "square": 2}.get(d["stroke-linecap"], 0))
    if "stroke-linejoin" in d:
        s = replace(s, join={"miter": 0, "round": 1, "bevel": 2}.get(d["stroke-linejoin"], 0))
    for key, attr in (("fill-opacity", "fill_opacity"), ("stroke-opacity", "stroke_opacity")):
        if key in d:
            s = replace(s, **{attr: max(0.0, min(1.0, float(d[key])))})
    if "opacity" in d:
        s = replace(s, opacity=s.opacity * max(0.0, min(1.0, float(d["opacity"]))))
    if "fill-rule" in d:
        s = replace(s, evenodd=d["fill-rule"] == "evenodd")
    if "vector-effect" in d:
        s = replace(s, non_scaling=d["vector-effect"] == "non-scaling-stroke")
    if "font-size" in d:
        s = replace(s, size=_length(d["font-size"], 16.0))
    if "font-weight" in d:
        w = d["font-weight"]
        s = replace(s, bold=w in ("bold", "bolder") or (w.isdigit() and int(w) >= 600))
    if "font-style" in d:
        s = replace(s, italic=d["font-style"] in ("italic", "oblique"))
    if "text-anchor" in d:
        s = replace(s, anchor=d["text-anchor"])
    if "font-family" in d:
        family = _family(d["font-family"])
        if family is None:
            warnings.append(f"The font '{d['font-family']}' is drawn as Helvetica")
        s = replace(s, family=family or "helvetica")
    return s


_FAMILY_NAMES = {"arial": "helvetica", "helvetica": "helvetica", "sans-serif": "helvetica", "liberation sans": "helvetica", "times new roman": "times", "times": "times",
                 "serif": "times", "liberation serif": "times", "courier new": "courier", "courier": "courier", "monospace": "courier", "liberation mono": "courier"}


def _family(css: str) -> str | None:
    """The base-14 family a CSS ``font-family`` list asks for: the first name in the list this writer has (Helvetica, Times or Courier), or None when it has none."""
    for name in css.split(","):
        key = name.strip().strip("'\"").strip().lower()
        if key in _FAMILY_NAMES:
            return _FAMILY_NAMES[key]
    return None


# ------------------------------------------------------------------------------------------------------------------------------ geometry
def _arc_to_beziers(x1: float, y1: float, rx: float, ry: float, phi: float, large: int, sweep: int, x2: float, y2: float) -> list[tuple[float, ...]]:
    """An SVG elliptical arc as cubic Béziers (SVG implementation notes, F.6)."""
    if (x1, y1) == (x2, y2):
        return []
    if rx == 0 or ry == 0:
        return [(x1, y1, x2, y2, x2, y2)]
    rx, ry = abs(rx), abs(ry)
    cp, sp = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    co = math.sqrt(max(0.0, num / den)) * (-1 if large == sweep else 1) if den else 0.0
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx, cy = cp * cxp - sp * cyp + (x1 + x2) / 2, sp * cxp + cp * cyp + (y1 + y2) / 2

    def angle(ux: float, uy: float, vx: float, vy: float) -> float:
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a
    t1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = max(1, math.ceil(abs(dt) / (math.pi / 2) - 1e-9))
    step = dt / n
    k = 4.0 / 3.0 * math.tan(step / 4)
    out = []
    for i in range(n):
        a, b = t1 + i * step, t1 + (i + 1) * step
        ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
        pts = [(ca - k * sa, sa + k * ca), (cb + k * sb, sb - k * cb), (cb, sb)]
        out.append(tuple(v for px, py in pts for v in (cp * rx * px - sp * ry * py + cx, sp * rx * px + cp * ry * py + cy)))
    return out


_PATH_TOKEN = re.compile(rf"([MmLlHhVvCcSsQqTtAaZz])|({_NUM})")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


def parse_path(d: str) -> list[tuple[str, tuple[float, ...]]]:
    """Path data as absolute segments: ``M x y``, ``L x y``, ``C x1 y1 x2 y2 x y`` and ``Z`` (arcs and quadratic curves become cubic Béziers)."""
    tokens: list[Any] = []
    pos = 0
    for hit in _PATH_TOKEN.finditer(d):
        gap = d[pos:hit.start()]
        if gap.strip(" ,\t\r\n"):
            raise SvgUnsupported(f"The path data contains '{gap.strip()}'")
        pos = hit.end()
        tokens.append(hit.group(1) if hit.group(1) else float(hit.group(2)))
    if d[pos:].strip(" ,\t\r\n"):
        raise SvgUnsupported("The path data ends with something unreadable")
    out: list[tuple[str, tuple[float, ...]]] = []
    i, cur, start, prev_cmd, last_c, last_q = 0, (0.0, 0.0), (0.0, 0.0), "", None, None
    cmd = ""
    while i < len(tokens):
        if isinstance(tokens[i], str):
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                out.append(("Z", ()))
                cur = start
                prev_cmd, last_c, last_q = "Z", None, None
                continue
        elif not cmd:
            raise SvgUnsupported("The path data does not start with a command")
        up, rel = cmd.upper(), cmd.islower()
        n = _ARGS[up]
        args = tokens[i:i + n]
        if len(args) < n or any(isinstance(a, str) for a in args):
            raise SvgUnsupported(f"The path command '{cmd}' is missing numbers")
        i += n
        ox, oy = cur if rel else (0.0, 0.0)
        if up == "M":
            cur = (args[0] + ox, args[1] + oy)
            start = cur
            out.append(("M", cur))
            cmd = "l" if rel else "L"
            last_c = last_q = None
        elif up == "L":
            cur = (args[0] + ox, args[1] + oy)
            out.append(("L", cur))
            last_c = last_q = None
        elif up == "H":
            cur = (args[0] + (cur[0] if rel else 0.0), cur[1])
            out.append(("L", cur))
            last_c = last_q = None
        elif up == "V":
            cur = (cur[0], args[0] + (cur[1] if rel else 0.0))
            out.append(("L", cur))
            last_c = last_q = None
        elif up in ("C", "S"):
            if up == "C":
                c1 = (args[0] + ox, args[1] + oy)
                c2, end = (args[2] + ox, args[3] + oy), (args[4] + ox, args[5] + oy)
            else:
                c1 = (2 * cur[0] - last_c[0], 2 * cur[1] - last_c[1]) if last_c else cur
                c2, end = (args[0] + ox, args[1] + oy), (args[2] + ox, args[3] + oy)
            out.append(("C", (*c1, *c2, *end)))
            cur, last_c, last_q = end, c2, None
        elif up in ("Q", "T"):
            if up == "Q":
                q, end = (args[0] + ox, args[1] + oy), (args[2] + ox, args[3] + oy)
            else:
                q = (2 * cur[0] - last_q[0], 2 * cur[1] - last_q[1]) if last_q else cur
                end = (args[0] + ox, args[1] + oy)
            c1 = (cur[0] + 2 / 3 * (q[0] - cur[0]), cur[1] + 2 / 3 * (q[1] - cur[1]))
            c2 = (end[0] + 2 / 3 * (q[0] - end[0]), end[1] + 2 / 3 * (q[1] - end[1]))
            out.append(("C", (*c1, *c2, *end)))
            cur, last_q, last_c = end, q, None
        else:                                                                        # A
            end = (args[5] + ox, args[6] + oy)
            for seg in _arc_to_beziers(cur[0], cur[1], args[0], args[1], args[2], int(args[3] != 0), int(args[4] != 0), end[0], end[1]):
                out.append(("C", seg))
            cur, last_c, last_q = end, None, None
        prev_cmd = up
    return out


def _flatten(segs: list[tuple[str, tuple[float, ...]]], m: Matrix) -> list[tuple[float, float]]:
    """The points of a path (curves at their control points: a bounding box that can only be larger than the curve)."""
    pts = []
    for kind, a in segs:
        for j in range(0, len(a), 2):
            pts.append(apply(m, a[j], a[j + 1]))
    return pts


# ----------------------------------------------------------------------------------------------------------------------------- the writer
@dataclass
class Options:
    colour_mode: str = "colour"
    max_dpi: int | None = None                       # pictures are reduced to this many pixels per inch when they have more (needs numpy)
    embed_fonts: bool = False                        # put the fonts inside the PDF (what every sheet export does); off, text names the standard PDF fonts


@dataclass
class Report:
    warnings: list[str] = field(default_factory=list)
    elements: int = 0
    texts: int = 0
    pictures: int = 0
    bad_characters: int = 0
    reduced_pictures: int = 0
    bbox: tuple[float, float, float, float] | None = None


class Painter:
    """Turns one parsed SVG sheet into content on a PDF page. ``base`` maps the SVG's root user space (millimetres, y down) onto the page."""

    def __init__(self, page: W.Page, options: Options, report: Report) -> None:
        self.page, self.options, self.report = page, options, report
        self._pictures: dict[int, Any] = {}

    # -- colour -------------------------------------------------------------------------------------------------------------
    def _tone(self, rgb: tuple[int, int, int], line: bool) -> tuple[float, float, float]:
        """Colour as the colour mode prints it: unchanged, as grey levels, or (monochrome) black for every line and every piece of text and grey levels for filled areas."""
        r, g, b = rgb
        mode = self.options.colour_mode
        if mode == "colour":
            return r / 255, g / 255, b / 255
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255
        if mode == "monochrome" and line:
            return 0.0, 0.0, 0.0
        return lum, lum, lum

    def _paint(self, style: Style, kind: str, text: bool = False) -> str:
        """The colour operator for a fill or a stroke."""
        rgb = style.fill if kind == "fill" else style.stroke
        assert rgb is not None
        return W.colour_ops(self._tone(rgb, kind == "stroke" or text), kind == "stroke")

    def _alpha(self, style: Style, fill: bool, stroke: bool) -> list[str]:
        """The graphics state for the opacity of the fill and the stroke (one state sets both), when either is not fully opaque."""
        a = style.fill_opacity * style.opacity if fill else 1.0
        b = style.stroke_opacity * style.opacity if stroke else 1.0
        return [f"/{self.page.state(a, b)} gs"] if a < 0.9999 or b < 0.9999 else []

    # -- traversal ----------------------------------------------------------------------------------------------------------
    def draw(self, root: ET.Element) -> None:
        width = _length(root.get("width"), 0.0)
        height = _length(root.get("height"), 0.0)
        vb = [float(x) for x in re.findall(_NUM, root.get("viewBox", ""))]
        if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
            raise SvgUnsupported("The sheet has no usable viewBox")
        width, height = width or vb[2], height or vb[3]
        m: Matrix = (width / vb[2], 0.0, 0.0, height / vb[3], -vb[0] * width / vb[2], -vb[1] * height / vb[3])
        self.page.emit("q", f"{W._num(m[0])} 0 0 {W._num(m[3])} {W._num(m[4])} {W._num(m[5])} cm")
        self._walk(root, Style(), m, 0)
        self.page.emit("Q")

    def _walk(self, el: ET.Element, inherited: Style, ctm: Matrix, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise SvgUnsupported("The sheet's drawing is nested too deeply")
        style = _derive(inherited, el, self.report.warnings)
        for child in el:
            tag = child.tag.replace(SVG, "")
            if tag in SKIPPED or "screen-only" in (child.get("class") or "").split():
                continue
            if tag not in DRAWN:
                raise SvgUnsupported(f"The sheet contains '{tag}', which cannot be written to a PDF")
            local = parse_transform(child.get("transform", "")) if child.get("transform") else IDENT
            cst = _derive(style, child, self.report.warnings)
            total = mul(ctm, local)
            self.report.elements += 1
            if tag == "g":
                if cst.opacity != style.opacity and child.get("opacity") is not None:
                    self.report.warnings.append("Group opacity is applied to each element of the group")
                self.page.emit("q", *([f"{' '.join(W._num(v) for v in local)} cm"] if local != IDENT else []))
                self._walk(child, cst, total, depth + 1)
                self.page.emit("Q")
                continue
            self.page.emit("q")
            if local != IDENT:
                self.page.emit(f"{' '.join(W._num(v) for v in local)} cm")
            if tag == "text":
                self._text(child, cst, total)
            elif tag == "image":
                self._image(child, cst, total)
            else:
                self._shape(child, tag, cst, total)
            self.page.emit("Q")

    # -- shapes -------------------------------------------------------------------------------------------------------------
    def _segments(self, el: ET.Element, tag: str) -> list[tuple[str, tuple[float, ...]]]:
        f = lambda k, d=0.0: _length(el.get(k), d)                                                              # noqa: E731
        if tag == "rect":
            x, y, w, h = f("x"), f("y"), f("width"), f("height")
            if f("rx") or f("ry"):
                raise SvgUnsupported("A rectangle with rounded corners cannot be written to a PDF")
            return [("M", (x, y)), ("L", (x + w, y)), ("L", (x + w, y + h)), ("L", (x, y + h)), ("Z", ())]
        if tag == "line":
            return [("M", (f("x1"), f("y1"))), ("L", (f("x2"), f("y2")))]
        if tag in ("polyline", "polygon"):
            nums = [float(v) for v in re.findall(_NUM, el.get("points", ""))]
            pts = list(zip(nums[0::2], nums[1::2]))
            if len(pts) < 2:
                return []
            return [("M", pts[0]), *[("L", p) for p in pts[1:]], *([("Z", ())] if tag == "polygon" else [])]
        if tag in ("circle", "ellipse"):
            cx, cy = f("cx"), f("cy")
            rx, ry = (f("r"), f("r")) if tag == "circle" else (f("rx"), f("ry"))
            if rx <= 0 or ry <= 0:
                return []
            k = 0.5522847498307936
            return [("M", (cx + rx, cy)), ("C", (cx + rx, cy + k * ry, cx + k * rx, cy + ry, cx, cy + ry)), ("C", (cx - k * rx, cy + ry, cx - rx, cy + k * ry, cx - rx, cy)),
                    ("C", (cx - rx, cy - k * ry, cx - k * rx, cy - ry, cx, cy - ry)), ("C", (cx + k * rx, cy - ry, cx + rx, cy - k * ry, cx + rx, cy)), ("Z", ())]
        return parse_path(el.get("d", ""))

    def _grow(self, pts: list[tuple[float, float]], pad: float = 0.0) -> None:
        box = W.paths_bbox(pts)
        if box is None:
            return
        old = self.report.bbox
        new = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
        self.report.bbox = new if old is None else (min(old[0], new[0]), min(old[1], new[1]), max(old[2], new[2]), max(old[3], new[3]))

    def _shape(self, el: ET.Element, tag: str, style: Style, ctm: Matrix) -> None:
        segs = self._segments(el, tag)
        if not segs:
            return
        fill = style.fill is not None and tag != "line"
        stroke = style.stroke is not None and style.stroke_width > 0
        scale = math.sqrt(abs(ctm[0] * ctm[3] - ctm[1] * ctm[2])) or 1.0
        width = style.stroke_width * PX_MM / scale if style.non_scaling else style.stroke_width
        self._grow(_flatten(segs, ctm), width * scale / 2 if stroke else 0.0)
        if not (fill or stroke):
            return
        ops: list[str] = self._alpha(style, fill, stroke)
        if fill:
            ops.append(self._paint(style, "fill"))
        if stroke:
            ops.append(self._paint(style, "stroke"))
            ops += [f"{W._num(width)} w", f"{style.cap} J", f"{style.join} j"]
            if style.dash:
                k = (width / style.stroke_width) if style.non_scaling and style.stroke_width else 1.0
                dash = list(style.dash) * (2 if len(style.dash) % 2 else 1)
                ops.append("[" + " ".join(W._num(d * k) for d in dash) + "] 0 d")
        path = []
        for kind, a in segs:
            path.append({"M": "{} {} m", "L": "{} {} l", "C": "{} {} {} {} {} {} c", "Z": "h"}[kind].format(*[W._num(v) for v in a]))
        painter = ("B*" if style.evenodd else "B") if fill and stroke else ("f*" if style.evenodd else "f") if fill else "S"
        self.page.emit(*ops, *path, painter)

    # -- text ---------------------------------------------------------------------------------------------------------------
    def _text(self, el: ET.Element, style: Style, ctm: Matrix) -> None:
        if style.fill is None:
            return
        runs: list[tuple[str, float, float, Style]] = []
        x0, y0 = _first(el.get("x")), _first(el.get("y"))
        dy0 = _first(el.get("dy"))
        base_x, base_y = x0 + 0.0, y0 + dy0
        if el.text and el.text.strip("\n") != "":
            runs.append((el.text, base_x, base_y, style))
        for child in el:
            if child.tag.replace(SVG, "") != "tspan":
                raise SvgUnsupported(f"The text contains '{child.tag.replace(SVG, '')}', which cannot be written to a PDF")
            ts = _derive(style, child, self.report.warnings)
            tx = _first(child.get("x"), base_x)
            ty = _first(child.get("y"), base_y) + _first(child.get("dy"))
            runs.append(("".join(child.itertext()), tx, ty, ts))
            if child.tail and child.tail.strip():
                runs.append((child.tail, tx, ty, style))
        for string, x, y, st in runs:
            if string == "":
                continue
            self.report.texts += 1
            if self.options.embed_fonts and self._embedded_text(string, x, y, st, ctm):
                continue
            width = W.text_width(string, st.size, st.bold, st.family, st.italic)
            x -= {"start": 0.0, "middle": width / 2, "end": width}.get(st.anchor, 0.0)
            raw, bad = W.encode(string)
            self.report.bad_characters += bad
            if bad:
                self.report.warnings.append(f"{bad} character(s) in '{string[:30]}' are not in the PDF font and were replaced by '?'")
            font = self.page.font(st.bold, st.italic, st.family)
            colour = self._paint(st, "fill", text=True)
            self.page.emit(*self._alpha(st, True, False), colour, "BT", f"/{font} 1 Tf", f"{W._num(st.size)} 0 0 {W._num(-st.size)} {W._num(x)} {W._num(y)} Tm", f"({W._esc(raw)}) Tj", "ET")
            lo = apply(ctm, x, y - st.size * 0.8)
            hi = apply(ctm, x + width, y + st.size * 0.25)
            self._grow([lo, hi, apply(ctm, x, y + st.size * 0.25), apply(ctm, x + width, y - st.size * 0.8)])

    def _embedded_text(self, string: str, x: float, y: float, st: Style, ctm: Matrix) -> bool:
        """Text in fonts that travel with the PDF. False when this computer has no font to embed (the caller then names the standard one)."""
        found, missing, notes = PF.runs(string, st.family, st.bold, st.italic)
        if found is None:
            self.report.warnings.append("The fonts are not embedded: " + ("no font file for them was found on this computer" if PF.available() else "the Python package fonttools is not installed"))
            return False
        self.report.warnings += notes
        self.report.bad_characters += len(missing)
        if missing:
            codes = ", ".join(f"{c} (U+{ord(c):04X})" for c in dict.fromkeys(missing))
            self.report.warnings.append(f"No font on this computer has {codes[:200]}: replaced by '?' in '{string[:30]}'")
        width = sum(g.advance for _, glyphs in found for g in glyphs) * st.size / 1000.0
        x -= {"start": 0.0, "middle": width / 2, "end": width}.get(st.anchor, 0.0)
        ops = [*self._alpha(st, True, False), self._paint(st, "fill", text=True), "BT"]
        cursor = x
        for face, glyphs in found:
            ops.append(f"/{self.page.embed(face, glyphs)} 1 Tf")
            plain = all(not g.dx and not g.dy and abs(g.advance - face.advance(face.font.getGlyphName(g.gid))) < 1e-6 for g in glyphs)
            for part in ([glyphs] if plain else [[g] for g in glyphs]):                  # a joined or stacked letter is placed by itself
                shift, rise = (0.0, 0.0) if plain else (part[0].dx * st.size / 1000.0, part[0].dy * st.size / 1000.0)
                ops += [f"{W._num(st.size)} 0 0 {W._num(-st.size)} {W._num(cursor + shift)} {W._num(y - rise)} Tm", "<" + "".join(f"{g.gid:04X}" for g in part) + "> Tj"]
                cursor += sum(g.advance for g in part) * st.size / 1000.0
        self.page.emit(*ops, "ET")
        self._grow([apply(ctm, px, py) for px in (x, x + width) for py in (y - st.size * 0.8, y + st.size * 0.25)])
        return True

    # -- pictures -----------------------------------------------------------------------------------------------------------
    def _image(self, el: ET.Element, style: Style, ctm: Matrix) -> None:
        href = el.get("href") or el.get("{http://www.w3.org/1999/xlink}href") or ""
        hit = re.fullmatch(r"data:image/(png|jpe?g);base64,([A-Za-z0-9+/=\s]+)", href)
        if not hit:
            raise SvgUnsupported("A picture on the sheet is not an embedded PNG or JPEG")
        try:
            data = base64.b64decode(hit.group(2), validate=False)
        except (binascii.Error, ValueError) as exc:
            raise SvgUnsupported("A picture on the sheet is not valid base64") from exc
        x, y, w, h = (_length(el.get(k)) for k in ("x", "y", "width", "height"))
        if w <= 0 or h <= 0:
            return
        if hit.group(1) != "png":
            jpeg = W.Jpeg(data)
            decoded = jpeg.pixels() if self.options.colour_mode != "colour" and jpeg.channels == 3 else None
            if decoded is None:                                                         # carried as it is, whatever its resolution: decoding and packing it again would lose quality
                if self.options.colour_mode != "colour" and jpeg.channels == 3:
                    self.report.warnings.append("A JPEG picture was kept in colour (turning it grey needs OpenCV)")
                name = self.page.image(self.page.doc.jpeg(jpeg))
                self.report.pictures += 1
                self._grow([apply(ctm, x, y), apply(ctm, x + w, y + h)])
                self.page.emit(f"{W._num(w)} 0 0 {W._num(-h)} {W._num(x)} {W._num(y + h)} cm", f"/{name} Do")
                return
            pic = decoded
        else:
            pic = W.decode_png(data)
        mm_w = abs(w * math.hypot(ctm[0], ctm[1]))
        dpi = pic.width / (mm_w / 25.4) if mm_w else 0
        cap = self.options.max_dpi
        if cap and dpi > cap * 1.01:
            factor = int(dpi // cap)
            if factor >= 2 and W._numpy() is not None:
                pic = W.reduce_picture(pic, factor)
                self.report.reduced_pictures += 1
            elif factor >= 2:
                self.report.warnings.append("A picture was kept at full resolution (reducing it needs numpy)")
        if self.options.colour_mode != "colour":
            pic = W.grey_picture(pic)
        name = self.page.image(self.page.doc.picture(pic, hit.group(2)[:64] + str(self.options.colour_mode) + str(pic.width)))
        self.report.pictures += 1
        self._grow([apply(ctm, x, y), apply(ctm, x + w, y + h)])
        self.page.emit(f"{W._num(w)} 0 0 {W._num(-h)} {W._num(x)} {W._num(y + h)} cm", f"/{name} Do")


def _first(value: str | None, default: float = 0.0) -> float:
    if value is None or not value.strip():
        return default
    nums = re.findall(_NUM, value)
    return float(nums[0]) if nums else default


def parse_svg(xml: str) -> ET.Element:
    if len(xml.encode("utf-8")) > MAX_SVG_BYTES:
        raise SvgUnsupported("The sheet's drawing is too large to export")
    head = xml[:2000].lower()
    if "<!doctype" in head or "<!entity" in xml[:20000].lower():
        raise SvgUnsupported("The sheet's drawing contains a document type declaration, which is not accepted")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise SvgUnsupported(f"The sheet's drawing is not valid SVG ({exc})") from exc
    if root.tag != f"{SVG}svg":
        raise SvgUnsupported("The sheet's drawing is not an SVG")
    return root


def page_size_mm(root: ET.Element) -> tuple[float, float]:
    """The paper size an SVG sheet declares (``width`` and ``height``, in millimetres)."""
    vb = [float(x) for x in re.findall(_NUM, root.get("viewBox", ""))]
    w = _length(root.get("width"), vb[2] if len(vb) == 4 else 0.0)
    h = _length(root.get("height"), vb[3] if len(vb) == 4 else 0.0)
    if w <= 0 or h <= 0:
        raise SvgUnsupported("The sheet's drawing declares no size")
    return w, h


def draw_sheet(page: W.Page, root: ET.Element, options: Options, scale: float = 1.0, offset: tuple[float, float] = (0.0, 0.0)) -> Report:
    """Draw ``root`` on ``page`` at ``scale`` (1 keeps every drawing scale), its top left corner at ``offset`` millimetres from the page's."""
    report = Report()
    painter = Painter(page, options, report)
    if scale != 1.0 or offset != (0.0, 0.0):
        page.emit("q", f"{W._num(scale)} 0 0 {W._num(scale)} {W._num(offset[0])} {W._num(offset[1])} cm")
    painter.draw(root)
    if scale != 1.0 or offset != (0.0, 0.0):
        page.emit("Q")
    return report
