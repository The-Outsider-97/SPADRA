"""A small, exact PDF writer for sheets: pages of different sizes, vector paths, text, PNG and JPEG pictures and the document's metadata.

It writes only what a sheet needs and nothing it cannot verify. The drawing is vector: lines, curves and fills are PDF path operators, text is real text, and a picture is a PNG pixel
image (with its transparency) or a JPEG, carried as it is. Text is set in fonts that travel inside the file (``embed``; the font files come from ``pdf_fonts``), so every viewer shows
the same letters, or in the base-14 fonts (Helvetica, Times, Courier) by name, for which a viewer substitutes the metric-compatible Arial or Liberation Sans.
Everything is written with the standard library; ``numpy`` is used, when installed, only to resample or convert pictures faster."""
from __future__ import annotations

import hashlib
import struct
import zlib
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from . import pdf_font_metrics as FM

MM = 72.0 / 25.4                                           # PDF points per millimetre
# The base-14 families a sheet can use, each as regular, bold, italic, bold italic (a viewer that does not have them substitutes metric-compatible fonts: Arial or Liberation
# Sans for Helvetica, Times New Roman or Liberation Serif for Times, Courier New or Liberation Mono for Courier).
FAMILIES = {"helvetica": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"), "times": ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
            "courier": ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique")}
FAMILY_ORDER = tuple(FAMILIES)
FONTS = {("regular", False): "Helvetica", ("bold", False): "Helvetica-Bold", ("regular", True): "Helvetica-Oblique", ("bold", True): "Helvetica-BoldOblique"}
MAX_PAGES = 500
MAX_PICTURE_PIXELS = 64_000_000


class PdfError(ValueError):
    """The document cannot be written as asked (a message for the person, not a code)."""


# ---------------------------------------------------------------------------------------------------------------------------------- text
def encode(text: str) -> tuple[bytes, int]:
    """The WinAnsi (Windows-1252) bytes of ``text``, and how many characters had no place in it (each is written as ``?``)."""
    out, bad = bytearray(), 0
    for ch in text:
        try:
            out += ch.encode("cp1252")
        except UnicodeEncodeError:
            out += b"?"
            bad += 1
    return bytes(out), bad


def _table(family: str, bold: bool, italic: bool) -> Sequence[int] | None:
    if family == "courier":
        return None                                                        # every Courier font is 600 units wide
    if family == "times":
        return {(False, False): FM.TIMES_REGULAR, (True, False): FM.TIMES_BOLD, (False, True): FM.TIMES_ITALIC, (True, True): FM.TIMES_BOLDITALIC}[(bold, italic)]
    return FM.BOLD if bold else FM.REGULAR                                 # Helvetica-Oblique has Helvetica's widths


def text_width(text: str, size: float, bold: bool = False, family: str = "helvetica", italic: bool = False) -> float:
    """The advance width of ``text`` set in a base-14 font (Helvetica, Times or Courier; bold, italic) at ``size``, in the unit of ``size``."""
    if family not in FAMILIES:
        raise PdfError(f"'{family}' is not a font this writer has (Helvetica, Times or Courier)")
    table = _table(family, bold, italic)
    if table is None:
        return 600 * len(text) * size / 1000.0
    total = 0
    for ch in text:
        try:
            code = ch.encode("cp1252")[0]
        except UnicodeEncodeError:
            code = ord("?")
        total += table[code - 32] if 32 <= code <= 255 else table[0]
    return total * size / 1000.0


def _esc(raw: bytes) -> str:
    return raw.decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").replace("\r", "\\r")


def _num(value: float) -> str:
    if value == 0:
        return "0"
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _pdf_date(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")


def _pdf_text(value: str) -> str:
    """A text string for the Info dictionary: PDFDocEncoding when it fits Latin-1, else UTF-16BE with a byte order mark."""
    try:
        return "(" + _esc(value.encode("latin-1")) + ")"
    except UnicodeEncodeError:
        return "<" + (b"\xfe\xff" + value.encode("utf-16-be")).hex() + ">"


# -------------------------------------------------------------------------------------------------------------------------------- pictures
class Jpeg:
    """A JPEG as it is: a PDF viewer decodes it itself, so the picture loses nothing. ``channels`` is 1 (grey) or 3 (colour)."""

    def __init__(self, data: bytes) -> None:
        if data[:2] != b"\xff\xd8":
            raise PdfError("A picture on the sheet is not a JPEG")
        pos, self.data = 2, data
        while pos + 4 <= len(data):
            if data[pos] != 0xFF:
                raise PdfError("A JPEG picture on the sheet is damaged")
            kind = data[pos + 1]
            if kind == 0xFF:
                pos += 1
                continue
            length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
            if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
                if pos + 10 > len(data) or kind not in (0xC0, 0xC1, 0xC2) or data[pos + 4] != 8:
                    raise PdfError("This kind of JPEG picture cannot be placed on a sheet")
                self.height, self.width = struct.unpack(">HH", data[pos + 5:pos + 9])
                self.channels = data[pos + 9]
                break
            if kind == 0xDA or length < 2:
                raise PdfError("A JPEG picture on the sheet is damaged")
            pos += 2 + length
        else:
            raise PdfError("A JPEG picture on the sheet is incomplete")
        if self.channels not in (1, 3):
            raise PdfError("A JPEG picture in printing colours (CMYK) cannot be placed on a sheet; convert it to RGB")
        if not self.width or not self.height or self.width * self.height > MAX_PICTURE_PIXELS:
            raise PdfError("A picture on the sheet is too large")
        if data.rstrip(b"\x00")[-2:] != b"\xff\xd9":
            raise PdfError("A JPEG picture on the sheet is incomplete")

    def pixels(self) -> "Picture | None":
        """The decoded picture (for greyscale output), when OpenCV is installed."""
        np = _numpy()
        try:
            import cv2
        except ImportError:
            return None
        bgr = cv2.imdecode(np.frombuffer(self.data, dtype=np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        return None if bgr is None else Picture(bgr.shape[1], bgr.shape[0], 3, bgr[:, :, ::-1].tobytes(), None)


class Picture:
    """A decoded PNG: ``width`` × ``height`` pixels, ``channels`` (1 grey or 3 colour) interleaved 8-bit samples, and an optional 8-bit ``alpha`` plane."""

    def __init__(self, width: int, height: int, channels: int, samples: bytes, alpha: bytes | None) -> None:
        self.width, self.height, self.channels, self.samples, self.alpha = width, height, channels, samples, alpha


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def _unfilter(raw: bytes, width: int, height: int, bpp: int) -> bytes:
    """Undo the PNG row filters. ``raw`` is the inflated image data: per row one filter byte, then the row."""
    stride = width * bpp
    if len(raw) < height * (stride + 1):
        raise PdfError("The picture's pixel data is shorter than its header says")
    out = bytearray(height * stride)
    prior = bytearray(stride)
    pos = 0
    for y in range(height):
        kind = raw[pos]
        row = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if kind == 0:
            pass
        elif kind == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif kind == 2:
            for i in range(stride):
                row[i] = (row[i] + prior[i]) & 255
        elif kind == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prior[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                upleft = prior[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, prior[i], upleft)) & 255
        else:
            raise PdfError(f"The picture uses an unknown PNG row filter ({kind})")
        out[y * stride:(y + 1) * stride] = row
        prior = row
    return bytes(out)


def decode_png(data: bytes) -> Picture:
    """Read a non-interlaced PNG into 8-bit grey or colour samples plus alpha."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise PdfError("A picture on the sheet is not a PNG")
    pos, header, idat, palette, trns = 8, None, [], b"", b""
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) < length or data[pos + 8 + length:pos + 12 + length] != struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF):
            raise PdfError("A picture on the sheet is damaged (a part of the file is incomplete or does not match its checksum)")
        pos += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if header is None or not idat:
        raise PdfError("A picture on the sheet is not a complete PNG")
    width, height, depth, ctype, _, _, interlace = header
    if interlace:
        raise PdfError("An interlaced PNG picture cannot be placed on a sheet")
    if width * height > MAX_PICTURE_PIXELS:
        raise PdfError("A picture on the sheet is too large")
    if depth not in {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}.get(ctype, ()):
        raise PdfError(f"A PNG with {depth} bits and colour type {ctype} cannot be placed on a sheet")
    per = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    bpp = per * max(1, depth // 8)
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as exc:
        raise PdfError("A picture on the sheet is damaged (its pixel data does not unpack)") from exc
    if depth < 8:                                               # several pixels in a byte: unpack them, a grey one to its full range
        packed = (width * depth + 7) // 8
        rows = _unfilter(raw, packed, height, 1)
        top, each = (1 << depth) - 1, 8 // depth
        spread = [bytes((((v >> (8 - depth * (i + 1))) & top) * (255 // top if ctype == 0 else 1)) for i in range(each)) for v in range(256)]
        pixels = b"".join(b"".join(spread[v] for v in rows[y * packed:(y + 1) * packed])[:width] for y in range(height))
    else:
        pixels = _unfilter(raw, width, height, bpp)
    if depth == 16:
        pixels = pixels[0::2]                                   # the high byte of each 16-bit sample
        bpp //= 2
    count = width * height
    if ctype == 3:
        if not palette or len(palette) % 3:
            raise PdfError("A palette picture has no usable palette")
        entries = [palette[i:i + 3] for i in range(0, len(palette), 3)]
        opacity = list(trns) + [255] * (len(entries) - len(trns))
        rgb = bytearray(count * 3)
        alpha = bytearray(count) if trns else None
        for i, index in enumerate(pixels):
            if index >= len(entries):
                raise PdfError("A palette picture refers to a colour that is not in its palette")
            rgb[3 * i:3 * i + 3] = entries[index]
            if alpha is not None:
                alpha[i] = opacity[index]
        return Picture(width, height, 3, bytes(rgb), bytes(alpha) if alpha is not None else None)
    if ctype in (0, 2):
        return Picture(width, height, 1 if ctype == 0 else 3, pixels, None)
    channels = per - 1
    return Picture(width, height, channels, b"".join(pixels[i * per:i * per + channels] for i in range(count)) if per != 2 else pixels[0::2],
                   pixels[per - 1::per])


def _numpy() -> Any:
    try:
        import numpy
        return numpy
    except ImportError:                                           # pragma: no cover - numpy is optional
        return None


def reduce_picture(pic: Picture, factor: int) -> Picture:
    """Average ``factor`` × ``factor`` pixel blocks into one (needs numpy; the caller checks)."""
    np = _numpy()
    w, h = pic.width // factor, pic.height // factor
    if np is None or w < 1 or h < 1:
        return pic

    def block(plane: bytes, ch: int) -> bytes:
        a = np.frombuffer(plane, dtype=np.uint8).reshape(pic.height, pic.width, ch)[:h * factor, :w * factor].astype(np.uint32)
        a = a.reshape(h, factor, w, factor, ch).mean(axis=(1, 3))
        return np.rint(a).astype(np.uint8).tobytes()
    return Picture(w, h, pic.channels, block(pic.samples, pic.channels), block(pic.alpha, 1) if pic.alpha is not None else None)


def grey_picture(pic: Picture) -> Picture:
    """The same picture as luminance (Rec. 601 weights) in one channel."""
    if pic.channels == 1:
        return pic
    s = pic.samples
    grey = bytes((299 * r + 587 * g + 114 * b + 500) // 1000 for r, g, b in zip(s[0::3], s[1::3], s[2::3]))
    return Picture(pic.width, pic.height, 1, grey, pic.alpha)


# ------------------------------------------------------------------------------------------------------------------------------- document
class Page:
    def __init__(self, doc: "PdfDocument", width_mm: float, height_mm: float, label: str = "") -> None:
        self.doc, self.width_mm, self.height_mm, self.label = doc, width_mm, height_mm, label
        self.ops: list[str] = []
        self.fonts: set[str] = set()
        self.embedded: dict[str, Any] = {}                       # resource name -> the document's record of an embedded font
        self.images: dict[str, int] = {}
        self.states: dict[str, tuple[float, float]] = {}
        self.ops.append(f"{_num(MM)} 0 0 {_num(-MM)} 0 {_num(height_mm * MM)} cm")      # millimetres, y down: the system an SVG sheet is drawn in

    def emit(self, *ops: str) -> None:
        self.ops.extend(ops)

    def font(self, bold: bool, italic: bool, family: str = "helvetica") -> str:
        if family not in FAMILIES:
            raise PdfError(f"'{family}' is not a font this writer has (Helvetica, Times or Courier)")
        name = f"F{FAMILY_ORDER.index(family) * 4 + int(bold) + 2 * int(italic) + 1}"
        self.fonts.add(name)
        return name

    def embed(self, face: Any, glyphs: Iterable[Any]) -> str:
        """The resource name of an embedded font, with these glyphs added to what the file carries of it."""
        record = self.doc._faces.setdefault(str(face.path), {"name": f"E{len(self.doc._faces) + 1}", "face": face, "glyphs": {}})
        for g in glyphs:
            if g.text or g.gid not in record["glyphs"]:
                record["glyphs"].setdefault(g.gid, g.text)
        self.embedded[record["name"]] = record
        return record["name"]

    def state(self, fill: float, stroke: float) -> str:
        key = (round(fill, 4), round(stroke, 4))
        name = "G" + str(len(self.states) + 1) if key not in self.states.values() else next(n for n, v in self.states.items() if v == key)
        self.states[name] = key
        return name

    def image(self, obj: int) -> str:
        for name, existing in self.images.items():
            if existing == obj:
                return name
        name = f"I{len(self.images) + 1}"
        self.images[name] = obj
        return name


class PdfDocument:
    def __init__(self, title: str = "", author: str = "", subject: str = "", keywords: str = "", creator: str = "SPADRA", created: datetime | None = None) -> None:
        self.info = {"Title": title, "Author": author, "Subject": subject, "Keywords": keywords, "Creator": creator, "Producer": "SPADRA sheet export"}
        self.created = created or datetime.now(timezone.utc)
        self.pages: list[Page] = []
        self._objects: list[bytes | None] = []
        self._pictures: dict[str, int] = {}
        self._faces: dict[str, dict[str, Any]] = {}
        self.outline: list[tuple[str, int]] = []                  # (title, page index): the sheet list shown in a viewer's bookmark pane

    # -- low-level objects ----------------------------------------------------------------------------------------------------
    def _reserve(self) -> int:
        self._objects.append(None)
        return len(self._objects)

    def _put(self, number: int, body: bytes) -> None:
        self._objects[number - 1] = body

    def _stream(self, dictionary: str, data: bytes, compress: bool = True) -> bytes:
        if compress:
            data, filt = zlib.compress(data, 6), "/Filter /FlateDecode "
        else:
            filt = ""
        return f"<< {dictionary} {filt}/Length {len(data)} >>\nstream\n".encode("latin-1") + data + b"\nendstream"

    # -- content --------------------------------------------------------------------------------------------------------------
    def add_page(self, width_mm: float, height_mm: float, label: str = "") -> Page:
        if len(self.pages) >= MAX_PAGES:
            raise PdfError(f"A PDF holds at most {MAX_PAGES} pages here")
        if not (10.0 <= width_mm <= 5000.0 and 10.0 <= height_mm <= 5000.0):
            raise PdfError(f"A page of {width_mm:g} × {height_mm:g} mm is outside the sizes a PDF can carry here (10 to 5000 mm)")
        page = Page(self, width_mm, height_mm, label)
        self.pages.append(page)
        return page

    def picture(self, pic: Picture, key: str) -> int:
        """The object number of a pixel image (written once for equal pictures)."""
        digest = hashlib.sha256(key.encode("latin-1", "replace") + struct.pack(">II", pic.width, pic.height) + pic.samples + (pic.alpha or b"")).hexdigest()       # all of it: two views of one size can share their first rows
        if digest in self._pictures:
            return self._pictures[digest]
        number = self._reserve()
        space = "/DeviceGray" if pic.channels == 1 else "/DeviceRGB"
        extra = ""
        if pic.alpha is not None and any(v != 255 for v in pic.alpha):
            mask = self._reserve()
            self._put(mask, self._stream(f"/Type /XObject /Subtype /Image /Width {pic.width} /Height {pic.height} /ColorSpace /DeviceGray /BitsPerComponent 8", pic.alpha))
            extra = f"/SMask {mask} 0 R "
        self._put(number, self._stream(f"/Type /XObject /Subtype /Image /Width {pic.width} /Height {pic.height} /ColorSpace {space} /BitsPerComponent 8 {extra}".strip(), pic.samples))
        self._pictures[digest] = number
        return number

    def jpeg(self, pic: Jpeg) -> int:
        digest = hashlib.sha256(pic.data).hexdigest()
        if digest not in self._pictures:
            number = self._pictures[digest] = self._reserve()
            space = "/DeviceGray" if pic.channels == 1 else "/DeviceRGB"
            head = f"<< /Type /XObject /Subtype /Image /Width {pic.width} /Height {pic.height} /ColorSpace {space} /BitsPerComponent 8 /Filter /DCTDecode /Length {len(pic.data)} >>\nstream\n"
            self._put(number, head.encode("latin-1") + pic.data + b"\nendstream")
        return self._pictures[digest]

    def _write_face(self, record: Mapping[str, Any]) -> int:
        """An embedded TrueType font: only the glyphs that are used, their widths, and which characters they stand for (so the text can be searched and copied)."""
        face, glyphs = record["face"], record["glyphs"]
        data = face.subset(set(glyphs))
        tag = "".join(chr(65 + b % 26) for b in hashlib.sha256(data).digest()[:6])
        name = f"{tag}+{face.name}"
        k = 1000.0 / face.units
        font = face.font
        head, hhea, os2, post = font["head"], font["hhea"], font["OS/2"], font["post"]
        order = font.getGlyphOrder()
        number, child, descriptor, program, unicode_map = (self._reserve() for _ in range(5))
        self._put(program, self._stream(f"/Length1 {len(data)}", data))
        cap = getattr(os2, "sCapHeight", 0) or hhea.ascent
        flags = 4 | (64 if post.italicAngle else 0) | (1 if post.isFixedPitch else 0)
        self._put(descriptor, (f"<< /Type /FontDescriptor /FontName /{name} /Flags {flags} /FontBBox [{_num(head.xMin * k)} {_num(head.yMin * k)} {_num(head.xMax * k)} {_num(head.yMax * k)}] "
                               f"/ItalicAngle {_num(float(post.italicAngle))} /Ascent {_num(hhea.ascent * k)} /Descent {_num(hhea.descent * k)} /CapHeight {_num(cap * k)} "
                               f"/StemV {140 if os2.usWeightClass >= 600 else 80} /FontFile2 {program} 0 R >>").encode("latin-1"))
        widths = " ".join(f"{gid} [{_num(face.advance(order[gid]))}]" for gid in sorted(glyphs))
        self._put(child, (f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /{name} /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
                          f"/FontDescriptor {descriptor} 0 R /CIDToGIDMap /Identity /DW 1000 /W [{widths}] >>").encode("latin-1"))
        rows = [f"<{gid:04X}> <{text.encode('utf-16-be').hex().upper()}>" for gid, text in sorted(glyphs.items()) if text]
        blocks = "\n".join(f"{len(rows[i:i + 100])} beginbfchar\n" + "\n".join(rows[i:i + 100]) + "\nendbfchar" for i in range(0, len(rows), 100))
        cmap = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n/CMapName /Adobe-Identity-UCS def\n"
                f"/CMapType 2 def\n1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n{blocks}\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend")
        self._put(unicode_map, self._stream("", cmap.encode("ascii")))
        self._put(number, f"<< /Type /Font /Subtype /Type0 /BaseFont /{name} /Encoding /Identity-H /DescendantFonts [{child} 0 R] /ToUnicode {unicode_map} 0 R >>".encode("latin-1"))
        return number

    # -- the file -------------------------------------------------------------------------------------------------------------
    def save(self) -> bytes:
        if not self.pages:
            raise PdfError("There is no page to write")
        self._objects = [o for o in self._objects]               # keep the pictures already reserved
        catalog, tree = self._reserve(), self._reserve()
        fonts = {}
        for fam_index, family in enumerate(FAMILY_ORDER):
            for style, base in enumerate(FAMILIES[family]):                      # style 0 regular, 1 bold, 2 italic, 3 bold italic: the order of F-numbers
                name = f"F{fam_index * 4 + style + 1}"
                if any(name in p.fonts for p in self.pages):
                    number = self._reserve()
                    self._put(number, f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} /Encoding /WinAnsiEncoding >>".encode("latin-1"))
                    fonts[name] = number
        for record in self._faces.values():
            fonts[record["name"]] = self._write_face(record)
        page_numbers = []
        for page in self.pages:
            content, number = self._reserve(), self._reserve()
            self._put(content, self._stream("", "\n".join(page.ops).encode("latin-1")))
            resources = ""
            if page.fonts or page.embedded:
                resources += "/Font << " + " ".join(f"/{n} {fonts[n]} 0 R" for n in sorted({*page.fonts, *page.embedded})) + " >> "
            if page.images:
                resources += "/XObject << " + " ".join(f"/{n} {o} 0 R" for n, o in page.images.items()) + " >> "
            if page.states:
                resources += "/ExtGState << " + " ".join(f"/{n} << /ca {_num(v[0])} /CA {_num(v[1])} >>" for n, v in page.states.items()) + " >> "
            box = f"[0 0 {_num(page.width_mm * MM)} {_num(page.height_mm * MM)}]"
            self._put(number, f"<< /Type /Page /Parent {tree} 0 R /MediaBox {box} /CropBox {box} /Contents {content} 0 R /Resources << {resources}>> >>".encode("latin-1"))
            page_numbers.append(number)
        self._put(tree, f"<< /Type /Pages /Kids [{' '.join(f'{n} 0 R' for n in page_numbers)}] /Count {len(page_numbers)} >>".encode("latin-1"))
        outline = ""
        if self.outline:
            root, items = self._reserve(), []
            for title, index in self.outline:
                items.append(self._reserve())
            for k, ((title, index), number) in enumerate(zip(self.outline, items)):
                prev = f"/Prev {items[k - 1]} 0 R " if k else ""
                nxt = f"/Next {items[k + 1]} 0 R " if k + 1 < len(items) else ""
                self._put(number, f"<< /Title {_pdf_text(title)} /Parent {root} 0 R {prev}{nxt}/Dest [{page_numbers[index]} 0 R /Fit] >>".encode("latin-1"))
            self._put(root, f"<< /Type /Outlines /First {items[0]} 0 R /Last {items[-1]} 0 R /Count {len(items)} >>".encode("latin-1"))
            outline = f"/Outlines {root} 0 R /PageMode /UseOutlines "
        self._put(catalog, f"<< /Type /Catalog /Pages {tree} 0 R {outline}>>".encode("latin-1"))
        info = self._reserve()
        entries = " ".join(f"/{k} {_pdf_text(v)}" for k, v in self.info.items() if v)
        self._put(info, f"<< {entries} /CreationDate ({_pdf_date(self.created)}) /ModDate ({_pdf_date(self.created)}) >>".encode("latin-1"))
        out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for n, body in enumerate(self._objects, 1):
            if body is None:
                raise PdfError("Internal error: an object of the PDF was never written")
            offsets.append(len(out))
            out += f"{n} 0 obj\n".encode("latin-1") + body + b"\nendobj\n"
        start = len(out)
        out += f"xref\n0 {len(self._objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
        for off in offsets:
            out += f"{off:010d} 00000 n \n".encode("latin-1")
        out += f"trailer\n<< /Size {len(self._objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{start}\n%%EOF\n".encode("latin-1")
        return bytes(out)


def colour_ops(rgb: Sequence[float], stroke: bool) -> str:
    """``rg``/``RG`` for an (r, g, b) triple in 0..1, or ``g``/``G`` when the three are equal."""
    r, g, b = rgb
    if r == g == b:
        return f"{_num(r)} {'G' if stroke else 'g'}"
    return f"{_num(r)} {_num(g)} {_num(b)} {'RG' if stroke else 'rg'}"


def paths_bbox(points: Iterable[tuple[float, float]]) -> tuple[float, float, float, float] | None:
    pts = list(points)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)
