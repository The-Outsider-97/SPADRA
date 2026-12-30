"""Fonts, characters and pictures of an exported PDF, judged by two readers that share no code with the writer: pdfminer (through pdfplumber) for the text, its place and its fonts, and
PDFium for what a person sees."""
from __future__ import annotations

import base64
import io
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from applications.SPADRA import pdf_fonts as PF
from applications.SPADRA import pdfwrite as W
from applications.SPADRA import svgpdf as S
from applications.SPADRA.tests.test_sheet_print import png, svg

WHEN = datetime(2026, 12, 24, tzinfo=timezone.utc)
MM = 72 / 25.4


def export(body, *, embed=True, mode="colour", size=(210, 148), dpi=None):
    doc = W.PdfDocument(title="t", created=WHEN)
    page = doc.add_page(*size)
    report = S.draw_sheet(page, S.parse_svg(svg(*size, body=body)), S.Options(colour_mode=mode, max_dpi=dpi, embed_fonts=embed))
    return doc.save(), report


def words(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        page = pdf.pages[0]
        return page.extract_text(), page.chars, float(page.height)


def image(data, scale=3.0):
    import numpy as np
    import pypdfium2
    pdf = pypdfium2.PdfDocument(data)
    try:
        return np.asarray(pdf[0].render(scale=scale).to_numpy())[:, :, :3].copy()
    finally:
        pdf.close()


def text(value, x=20, y=40, **attrs):
    extra = "".join(f' {k.replace("_", "-")}="{v}"' for k, v in attrs.items())
    return f'<text x="{x}" y="{y}" font-size="8" fill="#000"{extra}>{value}</text>'


@unittest.skipUnless(PF.find("helvetica", False, False), "no Arial or equal-width font (or fontTools) on this computer")
class Embedded(unittest.TestCase):
    def test_every_family_and_style_travels_inside_the_file(self):
        body, y = "", 10
        for family in ("Arial, sans-serif", "Times New Roman, serif", "Courier New, monospace"):
            for weight, style in ((400, "normal"), (700, "normal"), (400, "italic"), (700, "italic")):
                body += text("Plattegrond 12", y=y, font_family=family, font_weight=weight, font_style=style)
                y += 10
        data, report = export(body)
        _, chars, _ = words(data)
        names = {c["fontname"] for c in chars}
        self.assertEqual(len(names), 12, names)
        self.assertTrue(all("+" in n for n in names), "a subset is named with its tag")
        self.assertEqual(data.count(b"/FontFile2"), 12)
        self.assertNotIn(b"/Type1", data)
        self.assertEqual(report.warnings, [])
        self.assertLess(len(data), 400_000, "only the letters used are in the file")

    def test_widths_and_places_are_those_of_the_standard_fonts_so_layouts_do_not_move(self):
        for family in ("Arial", "Times New Roman", "Courier New"):
            for anchor in ("start", "middle", "end"):
                body = text("Section A-A 1:50 (àéïöü)", x=100, font_family=family, text_anchor=anchor)
                spans = []
                for embed in (True, False):
                    _, chars, _ = words(export(body, embed=embed)[0])
                    spans.append((min(c["x0"] for c in chars), max(c["x1"] for c in chars), chars[0]["bottom"]))
                self.assertAlmostEqual(spans[0][0], spans[1][0], delta=0.15)
                self.assertAlmostEqual(spans[0][1], spans[1][1], delta=0.15)
        for family in W.FAMILIES:                                                                             # every character of the standard encoding, not only a sample
            for bold, italic in ((False, False), (True, False), (False, True), (True, True)):
                [(face, glyphs)], _, _ = PF.runs("".join(chr(c) for c in range(33, 127)) + "€äßçØ–…", family, bold, italic)
                self.assertAlmostEqual(sum(g.advance for g in glyphs) / 1000, W.text_width("".join(g.text for g in glyphs), 1, bold, family, italic), delta=0.05)

    def test_characters_outside_windows_1252_keep_their_shape_and_can_be_searched(self):
        for value in ("Łódź žluťoučký", "Δx ≤ 5 → Σ", "Ελληνικά", "Кухня 12 м²", "Ø ⌀ ∅ ± ½"):
            with self.subTest(value=value):
                if any(PF.find("helvetica", False, False).cmap.get(ord(c)) is None and PF._other_face(ord(c), False) is None for c in value):
                    self.skipTest("no font here has these characters")
                data, report = export(text(value))
                self.assertEqual((words(data)[0], report.warnings, report.bad_characters), (value, [], 0))
                self.assertGreater((image(data)[270:360] < 100).sum(), 200, "and it is drawn")

    def test_a_character_only_another_font_has_comes_from_that_font(self):
        base = PF.find("helvetica", False, False)
        ch = next((c for c in "中⌂☎ℵ✓" if ord(c) not in base.cmap and PF._other_face(ord(c), False)), None)
        if ch is None:
            self.skipTest("this computer has no wider font")
        data, report = export(text(f"A{ch}B"))
        found, chars, _ = words(data)
        self.assertEqual((found.replace(" ", ""), report.warnings), (f"A{ch}B", []))
        self.assertEqual(len({c["fontname"] for c in chars}), 2)
        xs = [c["x0"] for c in chars]
        self.assertEqual(xs, sorted(xs))

    def test_a_character_no_font_has_is_reported_by_its_code_never_dropped_in_silence(self):
        data, report = export(text("a\U0010fffd b"))
        self.assertEqual((words(data)[0], report.bad_characters), ("a? b", 1))
        self.assertTrue(any("U+10FFFD" in w for w in report.warnings), report.warnings)

    @unittest.skipUnless(__import__("importlib.util").util.find_spec("uharfbuzz"), "uharfbuzz")
    def test_joined_right_to_left_letters_are_shaped(self):
        value = "سلام"
        if PF._other_face(ord("س"), False) is None and ord("س") not in PF.find("helvetica", False, False).cmap:
            self.skipTest("no Arabic font here")
        [(face, glyphs)], missing, notes = PF.runs(value, "helvetica", False, False)
        self.assertEqual((missing, notes), ([], []))
        self.assertEqual("".join(g.text for g in reversed(glyphs)), value, "drawn from the last letter to the first")
        self.assertNotEqual([g.gid for g in reversed(glyphs)][:1], [face.gid(face.cmap[ord("س")])], "the first letter has its joined form")
        self.assertTrue(any("mixes" in n for n in PF.runs("Room שלום 12", "helvetica", False, False)[2]))
        export(text(value))

    def test_the_same_sheet_gives_the_same_bytes(self):
        body = text("Grundriß Łódź") + text("Snede", y=60, font_family="Times New Roman")
        self.assertEqual(export(body)[0], export(body)[0])

    def test_rotated_text_is_where_the_drawing_puts_it(self):
        data, _ = export(f'<g transform="translate(100 74) rotate(90)">{text("Hoek", x=0, y=0)}</g>')
        _, chars, height = words(data)
        self.assertTrue(all(abs(c["matrix"][0]) < 1e-6 and abs(c["matrix"][1]) > 0 for c in chars), "the letters stand on their side")
        self.assertAlmostEqual(chars[0]["matrix"][4] / MM, 100, delta=0.01)
        self.assertAlmostEqual((height - chars[0]["matrix"][5]) / MM, 74, delta=0.01)

    def test_a_font_that_may_not_be_embedded_is_not_and_the_sheet_says_so(self):
        with patch.object(PF, "find", return_value=None):
            data, report = export(text("Plan"))
        self.assertIn(b"/BaseFont /Helvetica ", data)
        self.assertTrue(any("not embedded" in w for w in report.warnings))


class DrawingFidelity(unittest.TestCase):
    def test_what_a_reader_draws_is_where_the_sheet_says_in_millimetres(self):
        import numpy as np
        scale = 4.0
        body = ('<rect x="30" y="20" width="50" height="25" fill="#ff0000"/><g transform="translate(120 60) rotate(30) scale(2)"><rect x="0" y="0" width="10" height="5" fill="#0000ff"/></g>'
                '<circle cx="50" cy="100" r="15" fill="#00ff00"/>')
        px = image(export(body)[0], scale)
        k = scale * MM
        red, blue, green = (np.argwhere((px[:, :, c] > 200) & (px[:, :, (c + 1) % 3] < 60) & (px[:, :, (c + 2) % 3] < 60)) for c in (0, 2, 1))
        if len(red) == 0 or red[:, 1].mean() / k > 100:                                          # PDFium hands out blue-green-red
            red, blue = blue, red
        self.assertAlmostEqual(red[:, 1].min() / k, 30, delta=0.15); self.assertAlmostEqual((red[:, 1].max() + 1) / k, 80, delta=0.15)
        self.assertAlmostEqual(red[:, 0].min() / k, 20, delta=0.15); self.assertAlmostEqual((red[:, 0].max() + 1) / k, 45, delta=0.15)
        self.assertAlmostEqual(len(red) / k / k, 50 * 25, delta=10)
        self.assertAlmostEqual(len(blue) / k / k, 20 * 10, delta=5)
        self.assertAlmostEqual(blue[:, 1].mean() / k, 120 + 10 * np.cos(np.radians(30)) - 5 * np.sin(np.radians(30)), delta=0.1)
        self.assertAlmostEqual(blue[:, 0].mean() / k, 60 + 10 * np.sin(np.radians(30)) + 5 * np.cos(np.radians(30)), delta=0.1)
        self.assertAlmostEqual(len(green) / k / k, np.pi * 225, delta=5)


class Pictures(unittest.TestCase):
    def place(self, data, kind, y=20):
        return f'<image x="20" y="{y}" width="40" height="20" href="data:image/{kind};base64,{base64.b64encode(data).decode()}"/>'

    def jpeg(self, colour=(200, 40, 40), size=(80, 40), **options):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("needs Pillow to make the picture")
        out = io.BytesIO()
        Image.new(options.pop("mode", "RGB"), size, colour).save(out, "JPEG", quality=95, **options)
        return out.getvalue()

    def test_a_jpeg_is_carried_as_it_is_and_drawn(self):
        for options in ({}, {"progressive": True}, {"mode": "L", "colour": 90}):
            data = self.jpeg(**options)
            pdf, report = export(self.place(data, "jpeg"))
            self.assertIn(data, pdf)
            self.assertEqual((report.pictures, report.warnings), (1, []))
            middle = image(pdf)[int(30 * 3 * MM), int(40 * 3 * MM)]
            want = (90, 90, 90) if options.get("mode") else (200, 40, 40)
            self.assertTrue(all(abs(int(a) - b) < 8 for a, b in zip(sorted(middle), sorted(want))), middle)

    def test_pictures_jpeg(self):
        with self.subTest("a jpeg in greyscale output is grey"):
            pdf, _ = export(self.place(self.jpeg(), "jpeg"), mode="greyscale")
            r, g, b = (int(v) for v in image(pdf)[int(30 * 3 * MM), int(40 * 3 * MM)])
            self.assertTrue(max(r, g, b) - min(r, g, b) <= 1 and 60 < r < 120, (r, g, b))
        with self.subTest("a damaged or unsupported jpeg is refused by name"):
            good = self.jpeg()
            for bad in (good[:-2], good[:30], b"\xff\xd8\xff\xd9", b"not a jpeg", self.jpeg(mode="CMYK", colour=(0, 0, 0, 0))):
                with self.assertRaises((W.PdfError, S.SvgUnsupported)):
                    export(self.place(bad, "jpeg"))

    def test_two_pictures_that_begin_alike_are_two_pictures(self):
        import zlib
        import struct

        def tall(last):
            rows = b"".join(b"\x00" + bytes((255, 255, 255) if y < 90 else last) * 100 for y in range(100))
            chunk = lambda k, b: struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b))                # noqa: E731
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 100, 100, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 0)) + chunk(b"IEND", b"")
        pdf, _ = export(self.place(tall((255, 0, 0)), "png") + self.place(tall((0, 0, 255)), "png", y=60))
        self.assertEqual(pdf.count(b"/Subtype /Image"), 2)

    def test_pngs_with_few_bits_per_pixel_are_read(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("needs Pillow to make the pictures")
        import numpy as np
        for bits in (1, 2, 4):
            for width in (7, 16, 33):
                values = np.arange(width * 5).reshape(5, width) % (1 << bits)
                im = Image.fromarray(values.astype(np.uint8), "P")
                palette = [(i * 37 % 256, i * 91 % 256, i * 151 % 256) for i in range(1 << bits)]
                im.putpalette([c for p in palette for c in p])
                out = io.BytesIO()
                im.save(out, "PNG", bits=bits)
                pic = W.decode_png(out.getvalue())
                self.assertEqual(pic.samples, b"".join(bytes(palette[v]) for v in values.flatten()))
        grey = io.BytesIO()
        Image.fromarray((np.arange(40).reshape(4, 10) % 2 * 255).astype(np.uint8)).convert("1").save(grey, "PNG")
        self.assertEqual(W.decode_png(grey.getvalue()).samples, bytes((np.arange(40) % 2 * 255).astype(np.uint8)))
        self.assertEqual(W.decode_png(png(4, 4)).width, 4)


if __name__ == "__main__":
    unittest.main()
