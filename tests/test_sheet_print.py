"""Batch printing and PDF export of sheets: the PDF writer, the SVG-to-PDF conversion, the plan, the staging of drawings, the job, the destinations and the failure rules."""
from __future__ import annotations

import base64
import io
import re
import struct
import subprocess
import shutil
import tempfile
import time
import unittest
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from applications.SPADRA import pdfwrite as W
from applications.SPADRA import sheet_print as SP
from applications.SPADRA import svgpdf as S
from applications.tools.errors import BadRequest, Conflict, LimitExceeded

from .harness import ServerCase

WHEN = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


def png(width: int, height: int, pixel: tuple[int, ...] = (255, 0, 0, 128), ctype: int = 6, filt: int = 0) -> bytes:
    """A real PNG of one colour; ``filt`` picks the row filter (0 none, 1 sub, 2 up, 3 average, 4 paeth) applied to genuine data."""
    per = {0: 1, 2: 3, 4: 2, 6: 4}[ctype]
    rows = [bytes(pixel[:per]) * width for _ in range(height)]
    data = bytearray()
    prior = bytes(width * per)
    for row in rows:
        if filt == 0:
            data += b"\x00" + row
        else:
            out = bytearray(len(row))
            for i, v in enumerate(row):
                a = row[i - per] if i >= per else 0
                b = prior[i]
                c = prior[i - per] if i >= per else 0
                pred = {1: a, 2: b, 3: (a + b) >> 1, 4: W._paeth(a, b, c)}[filt]
                out[i] = (v - pred) & 255
            data += bytes([filt]) + bytes(out)
        prior = row

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, ctype, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes(data))) + chunk(b"IEND", b"")


def svg(width: float = 841, height: float = 594, body: str = "", extra: str = "") -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}mm" height="{height:g}mm" viewBox="0 0 {width:g} {height:g}" {extra}>'
            f'<rect x="0" y="0" width="{width:g}" height="{height:g}" fill="#ffffff" stroke="#66717c" stroke-width="0.6"/>{body}</svg>')


def facts_of(data: bytes) -> dict:
    """What a PDF reader would find: the page boxes, whether every cross-reference offset points at its object, and each page's content (inflated)."""
    assert data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    start = int(re.search(rb"startxref\s+(\d+)", data).group(1))
    assert data[start:start + 4] == b"xref"
    size = int(re.search(rb"xref\s+0 (\d+)", data[start:]).group(1))
    entries = re.findall(rb"(\d{10}) (\d{5}) ([nf]) ", data[start:])
    assert len(entries) == size
    for n, (off, _, kind) in enumerate(entries):
        if kind == b"n":
            assert data[int(off):].startswith(f"{n} 0 obj".encode()), f"object {n} is not at its offset"
    boxes = [[float(x) for x in m.split()] for m in re.findall(rb"/MediaBox \[([^\]]+)\]", data) for m in [m.decode()]]
    contents = []
    for m in re.finditer(rb"/Contents (\d+) 0 R", data):
        obj = re.search(rb"\n" + m.group(1) + rb" 0 obj\n<< (.*?) >>\nstream\n", data, re.S)
        length = int(re.search(rb"/Length (\d+)", obj.group(1)).group(1))
        raw = data[obj.end():obj.end() + length]
        contents.append(zlib.decompress(raw).decode("latin-1"))
    return {"boxes": boxes, "contents": contents, "pages": len(boxes)}


class Metrics(unittest.TestCase):
    def test_helvetica_widths_are_the_real_ones(self):
        self.assertAlmostEqual(W.text_width("Hello", 1000), 2278)
        self.assertAlmostEqual(W.text_width("W", 1000, bold=True), 944)
        self.assertEqual(len(W.FM.REGULAR), 224)
        self.assertEqual(W.encode("m²·€"), (b"m\xb2\xb7\x80", 0))
        self.assertEqual(W.encode("→x"), (b"?x", 1))


class Pictures(unittest.TestCase):
    def test_pictures(self):
        with self.subTest("every png row filter decodes to the pixels that were written"):
            for filt in range(5):
                for ctype, pixel in ((6, (10, 200, 30, 99)), (2, (10, 200, 30)), (0, (77,)), (4, (77, 12))):
                    pic = W.decode_png(png(7, 5, pixel, ctype, filt))
                    self.assertEqual((pic.width, pic.height), (7, 5))
                    expected = {6: pixel[:3], 2: pixel, 0: pixel, 4: pixel[:1]}[ctype]
                    self.assertEqual(pic.samples[:len(expected)], bytes(expected), (filt, ctype))
                    self.assertEqual(pic.channels, 3 if ctype in (2, 6) else 1)
                    if ctype in (4, 6):
                        self.assertEqual(set(pic.alpha), {pixel[-1]})
        with self.subTest("damaged and unsupported pictures are refused with a reason"):
            with self.assertRaisesRegex(W.PdfError, "not a PNG"):
                W.decode_png(b"GIF89a....")
            good = png(4, 4)
            with self.assertRaisesRegex(W.PdfError, "damaged|shorter"):
                W.decode_png(good[:60] + bytes([good[60] ^ 255]) + good[61:])
            interlaced = bytearray(good)
            interlaced[28] = 1
            interlaced[29:33] = struct.pack(">I", zlib.crc32(bytes(interlaced[12:29])) & 0xFFFFFFFF)          # a well-formed file that is interlaced
            with self.assertRaisesRegex(W.PdfError, "interlaced"):
                W.decode_png(bytes(interlaced))
        with self.subTest("a picture with transparency is written with a soft mask and an opaque one without"):
            for pixel, mask in (((1, 2, 3, 128), True), ((1, 2, 3, 255), False)):
                doc = W.PdfDocument(created=WHEN)
                page = doc.add_page(100, 100)
                root = S.parse_svg(svg(100, 100, f'<image href="data:image/png;base64,{base64.b64encode(png(8, 8, pixel)).decode()}" x="10" y="10" width="40" height="30" preserveAspectRatio="none"/>'))
                S.draw_sheet(page, root, S.Options())
                self.assertEqual(b"/SMask" in doc.save(), mask)
        with self.subTest("a picture is reduced to the quality asked and never enlarged"):
            big = png(400, 300, (1, 2, 3, 255))
            for dpi, expect_reduced in ((100, True), (300, False)):                   # 400 px over 40 mm is 254 dpi
                doc = W.PdfDocument(created=WHEN)
                page = doc.add_page(100, 100)
                root = S.parse_svg(svg(100, 100, f'<image href="data:image/png;base64,{base64.b64encode(big).decode()}" x="10" y="10" width="40" height="30"/>'))
                rep = S.draw_sheet(page, root, S.Options(max_dpi=dpi))
                self.assertEqual(rep.reduced_pictures == 1, expect_reduced, dpi)
        with self.subTest("greyscale turns a picture into luminance"):
            pic = W.grey_picture(W.Picture(1, 1, 3, bytes([255, 0, 0]), None))
            self.assertEqual((pic.channels, pic.samples), (1, bytes([76])))


class Drawing(unittest.TestCase):
    def page(self, body: str, width: float = 200, height: float = 100, mode: str = "colour") -> tuple[str, S.Report]:
        doc = W.PdfDocument(created=WHEN)
        page = doc.add_page(width, height)
        rep = S.draw_sheet(page, S.parse_svg(svg(width, height, body)), S.Options(colour_mode=mode))
        return facts_of(doc.save())["contents"][0], rep

    def test_drawing(self):
        with self.subTest("a rectangle keeps its place and size in millimetres"):
            content, _ = self.page('<rect x="10" y="10" width="100" height="50" fill="none" stroke="#000000" stroke-width="0.5"/>')
            self.assertIn("10 10 m\n110 10 l\n110 60 l\n10 60 l\nh", content)
            self.assertIn("0.5 w", content)
        with self.subTest("stroke weights that do not scale are a width on the page whatever the drawing scale"):
            content, _ = self.page('<g transform="translate(0 100) scale(0.01 -0.01)"><path d="M0 0L5000 0" stroke="#000" stroke-width="1" vector-effect="non-scaling-stroke" stroke-dasharray="10 5"/></g>')
            self.assertIn("26.4583 w", content)                                      # 1 CSS pixel = 0.2646 mm, divided by the 0.01 scale
            self.assertIn("[264.5833 132.2917] 0 d", content)
            scaled, _ = self.page('<g transform="scale(0.01 -0.01)"><path d="M0 0L5000 0" stroke="#000" stroke-width="30"/></g>')
            self.assertIn("30 w", scaled)                                            # without the effect, the width is in the drawing's own units
        with self.subTest("text is text and its anchor uses the font widths"):
            content, rep = self.page('<text x="100" y="20" font-size="10" text-anchor="end" fill="#000">Hello</text><text x="100" y="40" font-size="10" text-anchor="middle" font-weight="700" fill="#000">Hello</text>')
            w = W.text_width("Hello", 10)
            self.assertIn(f"10 0 0 -10 {W._num(100 - w)} 20 Tm", content)
            self.assertIn(f"10 0 0 -10 {W._num(100 - W.text_width('Hello', 10, True) / 2)} 40 Tm", content)
            self.assertIn("(Hello) Tj", content)
            self.assertEqual(rep.texts, 2)
        with self.subTest("arcs become curves that end where the arc ends"):
            segs = S.parse_path("M0 0A50 50 0 0 1 100 0")
            self.assertEqual(segs[0], ("M", (0.0, 0.0)))
            ends = [a[-2:] for k, a in segs if k == "C"]
            self.assertEqual(len(ends), 2)
            self.assertAlmostEqual(ends[-1][0], 100.0, 6)
            self.assertAlmostEqual(ends[-1][1], 0.0, 6)
            mid = ends[0]                                                           # the half-way point of a half circle of radius 50 is at its top
            self.assertAlmostEqual(abs(mid[1]), 50.0, 6)
        with self.subTest("relative commands and shorthand curves"):
            segs = S.parse_path("m10 10 l5 0 h5 v5 z m1 1 c1 1 2 1 3 0 s2 -1 3 0 q1 1 2 0 t2 0")
            kinds = [k for k, _ in segs]
            self.assertEqual(kinds, ["M", "L", "L", "L", "Z", "M", "C", "C", "C", "C"])
            self.assertEqual(segs[3], ("L", (20.0, 15.0)))
            self.assertEqual(segs[5], ("M", (11.0, 11.0)))
        with self.subTest("opacity is written for the fill and the stroke separately"):
            content, _ = self.page('<path d="M0 0L10 0L10 10Z" fill="#000" fill-opacity="0.22" stroke="#000" stroke-opacity="0.5" stroke-width="1"/>')
            self.assertRegex(content, r"/G1 gs")
            doc = W.PdfDocument(created=WHEN)
            page = doc.add_page(50, 50)
            S.draw_sheet(page, S.parse_svg(svg(50, 50, '<path d="M0 0L10 0L10 10Z" fill="#000" fill-opacity="0.22" stroke="#000" stroke-opacity="0.5" stroke-width="1"/>')), S.Options())
            self.assertIn(b"/ca 0.22 /CA 0.5", doc.save())
        with self.subTest("colour modes"):
            body = '<rect x="5" y="5" width="20" height="20" fill="#1766bd" stroke="#b3261e" stroke-width="1"/><text x="5" y="50" font-size="4" fill="#b3261e">x</text>'
            colour, _ = self.page(body)
            self.assertIn("0.0902 0.4 0.7412 rg", colour)
            self.assertIn("0.702 0.149 0.1176 RG", colour)
            grey, _ = self.page(body, mode="greyscale")
            self.assertNotRegex(grey, r"[\d.]+ [\d.]+ [\d.]+ (rg|RG)")
            mono, _ = self.page(body, mode="monochrome")
            self.assertIn("0 G", mono)                                              # lines are black
            self.assertIn("0 g", mono)                                              # and so is text
        with self.subTest("what the pdf cannot reproduce is refused by name not dropped"):
            for body, message in (('<pattern id="p"/>', "pattern"), ('<foreignObject/>', "foreignObject"), ('<path d="M0 0L1 1" fill="url(#p)"/>', "colour"),
                                  ('<rect x="0" y="0" width="5" height="5" rx="1"/>', "rounded"), ('<image href="http://x/y.png" width="5" height="5"/>', "embedded PNG"),
                                  ('<path d="M0 0Q"/>', "missing"), ('<g transform="wobble(3)"/>', "transform")):
                with self.assertRaisesRegex(S.SvgUnsupported, message, msg=body):
                    self.page(body)
            with self.assertRaisesRegex(S.SvgUnsupported, "document type"):
                S.parse_svg('<!DOCTYPE svg [<!ENTITY a "b">]><svg xmlns="http://www.w3.org/2000/svg"/>')
            with self.assertRaisesRegex(S.SvgUnsupported, "not valid SVG"):
                S.parse_svg("<svg")

    def test_times_and_courier_are_written_as_those_fonts_with_their_own_widths(self):
        body = ('<text x="10" y="20" font-size="10" font-family="\'Times New Roman\', Times, serif" font-style="italic" font-weight="700" fill="#000" text-anchor="end">Plans</text>'
                '<text x="10" y="40" font-size="10" font-family="\'Courier New\', Courier, monospace" fill="#000" text-anchor="end">Plans</text>'
                '<text x="10" y="60" font-size="10" font-family="Arial, Helvetica, sans-serif" fill="#000" text-anchor="end">Plans</text>')
        content, rep = self.page(body)
        self.assertEqual(rep.warnings, [])
        self.assertIn(f"10 0 0 -10 {W._num(10 - W.text_width('Plans', 10, True, 'times', True))} 20 Tm", content)
        self.assertIn(f"10 0 0 -10 {W._num(10 - 30.0)} 40 Tm", content)                                    # five letters of 600 units at size 10
        doc = W.PdfDocument(title="fonts")
        page = doc.add_page(100, 100, "p")
        S.draw_sheet(page, S.parse_svg(svg(100, 100, body)), S.Options())
        data = doc.save()
        for base in (b"/BaseFont /Times-BoldItalic", b"/BaseFont /Courier ", b"/BaseFont /Helvetica "):
            self.assertIn(base, data)
        self.assertNotIn(b"/BaseFont /Times-Roman", data)                                                  # only the fonts that are used are in the file
        self.assertGreater(W.text_width("Plans", 10, True, "times", True), 0)
        self.assertNotEqual(W.text_width("Plans", 10, False, "times"), W.text_width("Plans", 10, False, "helvetica"))
        self.assertEqual(W.text_width("Plans", 10, False, "helvetica", True), W.text_width("Plans", 10, False, "helvetica"))      # Oblique has Helvetica's widths
        with self.assertRaises(W.PdfError):
            W.text_width("x", 10, family="comic")

    def test_a_font_the_writer_does_not_have_is_named_in_a_warning_and_drawn_as_helvetica(self):
        content, rep = self.page('<text x="1" y="9" font-size="4" font-family="Papyrus, fantasy" fill="#000">x</text>')
        self.assertTrue(any("Papyrus" in w and "Helvetica" in w for w in rep.warnings), rep.warnings)

    def test_characters_the_font_lacks_are_replaced_and_reported_never_dropped(self):
        content, rep = self.page('<text x="1" y="9" font-size="4">a → b</text>')
        self.assertIn("(a ? b) Tj", content)
        self.assertEqual(rep.bad_characters, 1)
        self.assertTrue(any("not in the PDF font" in w for w in rep.warnings))

    def test_screen_only_marks_and_the_editing_aids_are_not_printed(self):
        content, _ = self.page('<text x="3" y="6" font-size="4" class="screen-only">Changed since revision A</text><text x="3" y="12" font-size="4">kept</text>')
        self.assertNotIn("Changed", content)
        self.assertIn("(kept) Tj", content)


class Options(unittest.TestCase):
    def test_options(self):
        with self.subTest("options are checked and unknown ones refused"):
            self.assertEqual(SP.clean_options({})["layout"], "combined")
            with self.assertRaisesRegex(BadRequest, "Unknown print option"):
                SP.clean_options({"colour": "red"})
            for bad in ({"layout": "x"}, {"colour_mode": "sepia"}, {"quality": "ultra"}, {"fit_to": "A9"}, {"template": "{nope}"}, {"template": "{name"}, {"folder": "../x"}, {"folder": "a:b"}, {"destination": "ftp"}):
                with self.assertRaises(BadRequest, msg=bad):
                    SP.clean_options(bad)
            with self.assertRaises(Conflict):
                SP.clean_options({"overwrite": "replace"})
            self.assertEqual(SP.clean_options({"overwrite": "replace", "confirm_replace": True})["overwrite"], "replace")
            self.assertEqual(SP.clean_options({"fit_to": "A3 Landscape"})["fit_to"], "A3")
        with self.subTest("file names are safe on every system"):
            self.assertEqual(SP.safe_name('A101: Plan/Level "1"?'), "A101_ Plan-Level _1__")
            self.assertEqual(SP.safe_name("Plan (rev 2)"), "Plan (rev 2)")
            self.assertEqual(SP.safe_name("CON"), "_CON")
            self.assertEqual(SP.safe_name("  .. "), "sheet")
            self.assertEqual(SP.safe_name("Zeichnung Übersicht → 2"), "Zeichnung Übersicht _ 2")
            f = SP.SheetFacts("1", "A101", "Plan", "B", "A1 Landscape", 841, 594)
            self.assertEqual(SP.file_name("{number} {name} rev {revision} {index} {date} {project_number}", f, 3, "P", "42", WHEN), "A101 Plan rev B 03 2026-12-21 42")
        with self.subTest("fit to reports the factor and turns the paper to the sheets orientation"):
            landscape = SP.page_plan(SP.SheetFacts("1", "A1", "n", "", "A1 Landscape", 841, 594), "A3")
            self.assertEqual((round(landscape.page_width, 1), round(landscape.page_height, 1)), (420.0, 297.0))
            self.assertAlmostEqual(landscape.scale, 420 / 841, 6)
            self.assertAlmostEqual(landscape.offset[1], (297 - 594 * landscape.scale) / 2, 6)
            portrait = SP.page_plan(SP.SheetFacts("1", "A1", "n", "", "A1 Portrait", 594, 841), "A4")
            self.assertEqual((round(portrait.page_width), round(portrait.page_height)), (210, 297))
            same = SP.page_plan(SP.SheetFacts("1", "A1", "n", "", "A1 Landscape", 841, 594), None)
            self.assertEqual((same.scale, same.offset), (1.0, (0.0, 0.0)))


class Export(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        a = self.api
        a.post("/api/project/new", {"name": "Harbour: Office", "unit": "mm"})
        self.ids = [a.cmd("sheet.create", {"name": n, "number": num})["result"]["id"] for n, num in (("Ground floor", "A101"), ("Sections", "A201"), ("Details", "A301"))]
        a.cmd("sheet.set", {"id": self.ids[1], "key": "paper", "value": "A3 Portrait"})
        a.cmd("sheet.set", {"id": self.ids[2], "key": "paper", "value": "A4 Landscape"})
        self.dims = {self.ids[0]: (841.0, 594.0), self.ids[1]: (297.0, 420.0), self.ids[2]: (297.0, 210.0)}

    def revision(self) -> int:
        return self.api.get("/api/project/tree")["project"]["revision"]

    def drawing(self, sid: str, label: str = "") -> str:
        w, h = self.dims[sid]
        return svg(w, h, f'<text x="12" y="20" font-size="6" fill="#1d232a">{label or sid}</text><path d="M20 30L{w - 20:g} 30" stroke="#1d232a" stroke-width="0.7"/>')

    def export(self, ids, options=None, drawings=None):
        a = self.api
        opened = a.post("/api/print/session", {"sheets": ids, "options": options or {}})
        for sid in ids:
            data = (drawings or {}).get(sid, self.drawing(sid))
            if data is not None:
                a.post(f"/api/print/session/{opened['session']}/sheet/{sid}", {"svg": data})
        job = a.post("/api/jobs", {"kind": "export.sheets", "params": {"session": opened["session"]}})
        for _ in range(400):
            job = a.get(f"/api/jobs/{job['id']}")
            if job["status"] in ("done", "failed", "cancelled"):
                return opened, job
            time.sleep(0.05)
        self.fail("the export did not finish")

    def download(self, job) -> bytes:
        status, headers, data = self.api.raw("GET", f"/api/jobs/{job['id']}/file")
        self.assertEqual(status, 200)
        return data

    def test_the_plan_lists_every_sheet_with_its_own_page_and_the_reasons_it_cannot_be_exported(self):
        plan = self.api.post("/api/print/plan", {"sheets": self.ids, "options": {}})
        self.assertEqual([(s["number"], s["orientation"], s["page_width_mm"], s["page_height_mm"], s["ok"]) for s in plan["sheets"]],
                         [("A101", "Landscape", 841.0, 594.0, True), ("A201", "Portrait", 297.0, 420.0, True), ("A301", "Landscape", 297.0, 210.0, True)])
        fit = self.api.post("/api/print/plan", {"sheets": self.ids, "options": {"fit_to": "A4"}})
        self.assertEqual([s["page_width_mm"] for s in fit["sheets"]], [297.0, 210.0, 297.0])
        self.assertTrue(fit["notes"])
        self.assertEqual(fit["sheets"][2]["scale_factor"], 1.0)
        self.assertEqual(self.api.call("POST", "/api/print/plan", {"sheets": [self.ids[0], self.ids[0]]})[0], 400)
        self.assertEqual(self.api.call("POST", "/api/print/plan", {"sheets": []})[0], 400)
        gone = self.api.post("/api/print/plan", {"sheets": ["nope"]})
        self.assertFalse(gone["ok"])
        self.assertIn("no longer exists", gone["sheets"][0]["problems"][0])

    def test_all_sheets_as_one_pdf_in_the_order_asked_with_each_sheets_own_page_size(self):
        order = [self.ids[2], self.ids[0], self.ids[1]]
        _, job = self.export(order, {"layout": "combined"})
        self.assertEqual(job["status"], "done", job)
        self.assertEqual([s["number"] for s in job["result"]["sheets"]], ["A301", "A101", "A201"])
        self.assertEqual((job["result"]["exported"], job["result"]["failed"]), (3, 0))
        pdf = self.download(job)
        facts = facts_of(pdf)
        mm = 72 / 25.4
        self.assertEqual([(round(b[2] / mm), round(b[3] / mm)) for b in facts["boxes"]], [(297, 210), (841, 594), (297, 420)])
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf)) as reader:                       # an independent reader finds each sheet's own drawing on its own page
            for sid, page in zip(order, reader.pages):
                self.assertIn(sid, page.extract_text())
        self.assertIn(b"/Title (Harbour: Office - sheets)", pdf)
        self.assertEqual(len(re.findall(rb"/Title \(A\d+ ", pdf)), 3)            # a bookmark for every sheet
        tool = shutil.which("pdfinfo")
        if tool:
            with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
                fh.write(pdf), fh.flush()
                info = subprocess.run([tool, "-f", "1", "-l", "3", fh.name], capture_output=True, text=True, check=True).stdout
            self.assertIn("Pages:           3", info)
            self.assertRegex(info, r"Page\s+1 size:\s+841\.89 x 595\.276 pts \(A4\)")
            self.assertRegex(info, r"Page\s+2 size:\s+2383\.94 x 1683\.78 pts \(A1\)")
            self.assertRegex(info, r"Page\s+3 size:\s+841\.89 x 1190\.55 pts \(A3\)")

    def test_one_pdf_per_sheet_arrive_as_a_zip_named_from_the_pattern(self):
        _, job = self.export(self.ids, {"layout": "individual", "template": "{number} {name} (rev {revision})"})
        self.assertEqual(job["status"], "done", job)
        names = sorted(zipfile.ZipFile(io.BytesIO(self.download(job))).namelist())
        self.assertEqual(names, ["A101 Ground floor (rev 01).pdf", "A201 Sections (rev 01).pdf", "A301 Details (rev 01).pdf"])
        zipped = zipfile.ZipFile(io.BytesIO(self.download(job)))
        self.assertEqual(facts_of(zipped.read("A201 Sections (rev 01).pdf"))["pages"], 1)
        self.assertEqual([f["name"] for f in job["result"]["files"]], ["A101 Ground floor (rev 01).pdf", "A201 Sections (rev 01).pdf", "A301 Details (rev 01).pdf"])

    def test_one_individual_sheet_downloads_as_a_plain_pdf_and_equal_names_are_made_unique(self):
        _, job = self.export([self.ids[0]], {"layout": "individual"})
        self.assertTrue(self.download(job).startswith(b"%PDF"))
        _, job = self.export(self.ids, {"layout": "individual", "template": "same"})
        self.assertEqual(sorted(zipfile.ZipFile(io.BytesIO(self.download(job))).namelist()), ["same (2).pdf", "same (3).pdf", "same.pdf"])

    def test_a_sheet_that_fails_is_named_and_the_others_are_still_written(self):
        wrong = {self.ids[1]: svg(420, 297, "")}                                # the A3 portrait sheet's drawing arrives at the wrong size
        _, job = self.export(self.ids, {"layout": "combined"}, wrong)
        self.assertEqual(job["status"], "done")
        out = {s["number"]: s for s in job["result"]["sheets"]}
        self.assertEqual((out["A101"]["status"], out["A301"]["status"], out["A201"]["status"]), ("exported", "exported", "failed"))
        self.assertIn("420 × 297 mm", out["A201"]["error"])
        self.assertEqual(facts_of(self.download(job))["pages"], 2)
        self.assertEqual((job["result"]["exported"], job["result"]["failed"]), (2, 1))

    def test_stop_on_error_writes_nothing(self):
        _, job = self.export(self.ids, {"on_error": "stop"}, {self.ids[0]: "<svg"})
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["result"]["stopped"])
        self.assertFalse(job["hasFile"])
        self.assertEqual(job["result"]["files"], [])

    def test_a_sheet_that_places_something_that_is_gone_is_reported_not_exported(self):
        sheet = next(s for s in self.app.require().manifest["sheets"] if s["id"] == self.ids[0])
        sheet["viewports"].append({"id": "ghost", "view_id": "vanished", "x": 20, "y": 20, "scale": "1:100", "anchor": [0, 0]})
        plan = self.api.post("/api/print/plan", {"sheets": self.ids})
        self.assertFalse(plan["ok"])
        self.assertIn("no longer exists", plan["sheets"][0]["problems"][0])
        _, job = self.export(self.ids)
        out = {s["number"]: s["status"] for s in job["result"]["sheets"]}
        self.assertEqual(out, {"A101": "failed", "A201": "exported", "A301": "exported"})

    def test_fit_to_places_the_sheet_reduced_on_the_other_paper_and_says_so(self):
        _, job = self.export([self.ids[0]], {"fit_to": "A3"})
        facts = facts_of(self.download(job))
        mm = 72 / 25.4
        self.assertEqual((round(facts["boxes"][0][2] / mm), round(facts["boxes"][0][3] / mm)), (420, 297))
        self.assertIn(f"{W._num(420 / 841)} 0 0 {W._num(420 / 841)}", facts["contents"][0])
        self.assertAlmostEqual(job["result"]["sheets"][0]["scale_factor"], 420 / 841, 5)

    def test_a_folder_destination_never_overwrites_a_file_that_is_there(self):
        folder = self.dir / "data" / "exports" / "Harbour_ Office"
        opts = {"destination": "folder", "layout": "individual", "template": "{number}"}
        _, first = self.export([self.ids[0]], opts)
        self.assertEqual(first["result"]["written"][0]["name"], "A101.pdf")
        original = (folder / "A101.pdf").read_bytes()
        _, again = self.export([self.ids[0]], opts, {self.ids[0]: self.drawing(self.ids[0], "second")})
        self.assertEqual(again["result"]["written"][0]["name"], "A101 (2).pdf")
        self.assertEqual((folder / "A101.pdf").read_bytes(), original)
        _, refused = self.export([self.ids[0]], {**opts, "overwrite": "refuse"})
        self.assertFalse(refused["result"]["written"][0]["written"])
        self.assertEqual((folder / "A101.pdf").read_bytes(), original)
        _, replaced = self.export([self.ids[0]], {**opts, "overwrite": "replace", "confirm_replace": True}, {self.ids[0]: self.drawing(self.ids[0], "third")})
        self.assertTrue(replaced["result"]["written"][0]["replaced"])
        self.assertNotEqual((folder / "A101.pdf").read_bytes(), original)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["A101 (2).pdf", "A101.pdf"])
        self.assertFalse(replaced["hasFile"])

    def test_the_project_changing_while_the_sheets_were_prepared_stops_the_export(self):
        a = self.api
        opened = a.post("/api/print/session", {"sheets": [self.ids[0]]})
        a.post(f"/api/print/session/{opened['session']}/sheet/{self.ids[0]}", {"svg": self.drawing(self.ids[0])})
        a.cmd("sheet.set", {"id": self.ids[0], "key": "name", "value": "Renamed"})
        job = a.post("/api/jobs", {"kind": "export.sheets", "params": {"session": opened["session"]}})
        for _ in range(200):
            job = a.get(f"/api/jobs/{job['id']}")
            if job["status"] != "running" and job["status"] != "queued":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "failed")
        self.assertIn("changed", job["error"]["message"])
        self.assertEqual(a.call("POST", "/api/jobs", {"kind": "export.sheets", "params": {"session": opened["session"]}})[0], 200)     # the session is consumed: a second job fails on its own
        self.assertEqual(a.call("POST", f"/api/print/session/{opened['session']}/sheet/{self.ids[0]}", {"svg": "<svg/>"})[0], 404)

    def test_uploads_are_checked(self):
        a = self.api
        opened = a.post("/api/print/session", {"sheets": [self.ids[0]]})
        base = f"/api/print/session/{opened['session']}"
        self.assertEqual(a.call("POST", f"{base}/sheet/{self.ids[1]}", {"svg": "<svg/>"})[0], 400)          # not part of this export
        self.assertEqual(a.call("POST", f"{base}/sheet/{self.ids[0]}", {"svg": "hello"})[0], 400)
        self.assertEqual(a.call("POST", f"{base}/sheet/{self.ids[0]}", {})[0], 400)
        self.assertEqual(a.post(f"{base}/discard")["discarded"], True)
        self.assertEqual(a.call("POST", f"{base}/sheet/{self.ids[0]}", {"svg": "<svg/>"})[0], 404)

    def test_a_missing_drawing_is_reported_before_anything_is_written(self):
        _, job = self.export(self.ids, {}, {self.ids[1]: None})
        self.assertEqual(job["status"], "failed")
        self.assertIn("were not received", job["error"]["message"])

    def test_cancelling_stops_the_export_at_the_next_sheet(self):
        class Stop(Exception):
            pass

        def step(p, m):
            if "A201" in m:
                raise Stop()
        facts = SP.facts(self.app.require(), self.ids)
        with self.assertRaises(Stop):
            SP.build("P", "", facts, {sid: self.drawing(sid) for sid in self.ids}, {}, when=WHEN, step=step)

    def test_the_pdf_is_the_same_every_time_for_the_same_input(self):
        facts = SP.facts(self.app.require(), self.ids)
        drawings = {sid: self.drawing(sid) for sid in self.ids}
        one = SP.build("P", "", facts, drawings, {}, when=WHEN)
        two = SP.build("P", "", facts, drawings, {}, when=WHEN)
        self.assertEqual(one.files[0][1], two.files[0][1])


if __name__ == "__main__":
    unittest.main()
