"""Uji operasi PDF: python test_core.py"""

import tempfile
import unittest
import unittest.mock
from pathlib import Path

import pymupdf

from core import PdfDoc, parse_ranges, risky_content


def make_pdf(path, labels, rotation=0):
    with pymupdf.open() as doc:
        for label in labels:
            page = doc.new_page()
            page.insert_text((72, 100), label, fontsize=14)
            page.insert_text((72, 120), f"baris bawah {label}", fontsize=14)
            page.set_rotation(rotation)
        doc.save(path)


def texts(pdf):
    return [p.get_text().split("\n")[0] for p in pdf.doc]


def center_of(pdf, page, needle):
    p = pdf.doc[page]
    r = p.search_for(needle)[0] * p.rotation_matrix
    return ((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        make_pdf(self.dir / "a.pdf", ["A1", "A2"])
        make_pdf(self.dir / "b.pdf", ["B1"])
        self.pdf = PdfDoc()
        self.pdf.open(str(self.dir / "a.pdf"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_reorder_delete_undo(self):
        self.pdf.append([str(self.dir / "b.pdf")])
        self.assertEqual(texts(self.pdf), ["A1", "A2", "B1"])
        self.pdf.reorder([2, 0, 1])
        self.assertEqual(texts(self.pdf), ["B1", "A1", "A2"])
        self.pdf.delete([1])
        self.assertEqual(texts(self.pdf), ["B1", "A2"])
        self.pdf.undo()
        self.assertEqual(texts(self.pdf), ["B1", "A1", "A2"])
        self.pdf.redo()
        self.assertEqual(len(self.pdf), 2)
        with self.assertRaises(ValueError):
            self.pdf.delete([0, 1])

    def test_append_image(self):
        image = self.dir / "img.png"
        self.pdf.doc[0].get_pixmap().save(image)
        self.pdf.append([str(image)], at=1)
        self.assertEqual(len(self.pdf), 3)
        self.assertTrue(self.pdf.doc[1].get_images())

    def test_replace_text(self):
        for rotation in (0, 90, 180, 270):
            path = self.dir / f"r{rotation}.pdf"
            make_pdf(path, ["Rapat hari Senin"], rotation)
            self.pdf.open(str(path))
            run = self.pdf.text_run_at(0, center_of(self.pdf, 0, "Rapat hari Senin"))
            self.assertEqual(run.text, "Rapat hari Senin")
            self.pdf.replace_text(run, "Rapat hari Rabu")
            out = self.pdf.doc[0].get_text().replace("\xa0", " ")
            self.assertIn("Rapat hari Rabu", out)
            self.assertIn("baris bawah Rapat hari Senin", out)
            self.assertEqual(out.count("Senin"), 1)
            self.assertEqual(self.pdf.doc[0].rotation, rotation)
            new = self.pdf.doc[0].search_for("Rapat hari Rabu")[0]
            self.assertAlmostEqual(new.x0, 72, delta=2)

    def test_redact_and_markup(self):
        r = self.pdf.doc[0].search_for("A1")[0]
        self.assertTrue(self.pdf.markup(0, tuple(r), "highlight"))
        self.assertFalse(self.pdf.markup(0, (400, 400, 450, 450), "highlight"))
        self.pdf.redact(0, (60, 85, 300, 104))
        self.assertNotIn("A1\n", self.pdf.doc[0].get_text().split("baris")[0])

    def test_add_content(self):
        image = self.dir / "sig.png"
        self.pdf.doc[0].get_pixmap().save(image)
        self.pdf.add_text(0, (100, 300), "teks baru", 12)
        self.pdf.add_note(0, (100, 340), "catatan")
        self.pdf.add_box(0, (100, 360, 200, 400))
        self.pdf.add_image(0, (300, 300, 400, 400), str(image))
        self.pdf.watermark("RAHASIA")
        self.pdf.stamp("{n} / {total}")
        out = self.pdf.doc[0].get_text().replace("\xa0", " ")
        for expected in ("teks baru", "RAHASIA", "1 / 2"):
            self.assertIn(expected, out)

    def test_sanitize_removes_active_content(self):
        doc = self.pdf.doc
        catalog = doc.pdf_catalog()
        doc.xref_set_key(catalog, "OpenAction", "<</S/JavaScript/JS(app.alert(1))>>")
        doc[0].insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(0, 0, 50, 50), "uri": "https://bps.go.id"})
        doc[0].insert_link({"kind": pymupdf.LINK_LAUNCH, "from": pymupdf.Rect(60, 0, 90, 50), "file": "virus.exe"})
        doc.embfile_add("a.exe", b"MZ")
        doc[1].add_file_annot((50, 50), b"MZ", "b.exe")
        self.assertEqual(len(risky_content(doc)), 3)
        self.pdf.sanitize()
        out = str(self.dir / "clean.pdf")
        self.pdf.save(out)
        with pymupdf.open(out) as clean:
            self.assertEqual(risky_content(clean), [])
            self.assertEqual([x["uri"] for x in clean[0].get_links() if "uri" in x], ["https://bps.go.id"])
        raw = Path(out).read_bytes()
        self.assertNotIn(b"virus.exe", raw)
        self.assertNotIn(b"app.alert", raw)

    def test_redact_removes_copies(self):
        doc = self.pdf.doc
        doc.set_metadata({"title": "Surat A1x"})
        doc[0].insert_text((72, 300), "RAHASIA123", fontsize=14)
        doc.set_metadata({"title": "Surat RAHASIA123"})
        doc.set_toc([[1, "Bab rahasia123", 1]])
        doc.set_xml_metadata("<x>RAHASIA123</x>")
        doc[1].add_text_annot((50, 50), "lihat RAHASIA123")
        for redact in (
            lambda: self.pdf.redact(0, tuple(self.pdf.doc[0].search_for("RAHASIA123")[0])),
            lambda: self.pdf.redact_pages([0]),
        ):
            redact()
            doc = self.pdf.doc
            left = [doc.metadata["title"], doc.get_toc()[0][1], doc.get_xml_metadata()]
            left += [a.info["content"] for a in doc[1].annots()]
            self.assertNotIn("rahasia123", " ".join(left).lower())
            self.pdf.undo()

    def test_redact_copies_whole_words_only(self):
        self.pdf.doc[0].insert_text((72, 300), "Ani", fontsize=14)
        self.pdf.doc.set_metadata({"title": "Daniel, ANI, berkas_ani.pdf"})
        self.pdf.redact(0, tuple(self.pdf.doc[0].search_for("Ani")[0]))
        self.assertEqual(self.pdf.doc.metadata["title"], "Daniel, [disensor], berkas_[disensor].pdf")

    def test_password_roundtrip(self):
        locked = str(self.dir / "locked.pdf")
        self.pdf.set_password("rahasia123")
        self.pdf.save(locked)
        with self.assertRaises(PermissionError):
            PdfDoc().open(locked)
        other = PdfDoc()
        other.open(locked, "rahasia123")
        other.rotate([0], 90)
        other.undo()
        other.save(locked)
        with self.assertRaises(PermissionError):
            PdfDoc().open(locked)

    def test_save_split_export(self):
        self.pdf.rotate([0], 90)
        self.pdf.save(str(self.dir / "a.pdf"), compress=True)
        self.assertFalse(self.pdf.dirty)
        files = self.pdf.split(str(self.dir), 1, "bagian")
        self.assertEqual(len(files), 2)
        with self.assertRaises(FileExistsError):
            self.pdf.split(str(self.dir), 1, "bagian")
        self.pdf.export_text(str(self.dir / "a.txt"))
        self.assertEqual(len(self.pdf.export_images(str(self.dir), "img")), 2)
        self.pdf.export_word(str(self.dir / "a.docx"))
        self.assertGreater((self.dir / "a.docx").stat().st_size, 1000)

    def test_replace_scan(self):
        for rotation in (0, 90, 180, 270):
            # halaman "scan": teks dijadikan gambar, ditempel tegak di halaman berotasi
            with pymupdf.open() as src:
                page = src.new_page(width=400, height=300)
                page.insert_text((60, 100), "NOMOR LAMA 123", fontsize=14)
                page.draw_line((40, 120), (360, 120))
                pix = page.get_pixmap(dpi=200)
            path = self.dir / f"scan{rotation}.pdf"
            with pymupdf.open() as doc:
                size = (300, 400) if rotation in (90, 270) else (400, 300)
                page = doc.new_page(width=size[0], height=size[1])
                page.set_rotation(rotation)
                page.insert_image(page.rect * page.derotation_matrix, pixmap=pix, rotate=rotation)
                doc.save(path)
            self.pdf.open(str(path))
            self.assertTrue(self.pdf.is_scan(0))
            area = self.pdf.scan_area(0, (50, 80, 300, 126))
            self.assertAlmostEqual(area.ink[0], 61, delta=2)
            self.assertAlmostEqual(area.baseline, 100, delta=1.5)
            self.assertAlmostEqual(area.size, 14, delta=1.5)
            self.pdf.replace_scan(0, area, "BARU 9", "Arial", 0, area.size)
            after = self.pdf.scan_area(0, (50, 80, 300, 126))
            self.assertAlmostEqual(after.ink[0], 61, delta=2)
            self.assertAlmostEqual(after.baseline, 100, delta=1.5)
            self.assertLess(after.ink[2], area.ink[2] - 30)  # sisa tulisan lama hilang
            self.assertIn("BARU", self.pdf.doc[0].get_text())

    def test_edit_upright_text_on_rotated_page(self):
        # lembar landscape: tulisan tegak di layar tetapi berputar di dalam berkas
        path = str(self.dir / "landscape.pdf")
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.set_rotation(90)
            page.insert_text(pymupdf.Point(100, 200) * page.derotation_matrix, "Judul Lama", fontsize=16, rotate=90)
            doc.save(path)
        self.pdf.open(path)
        run = self.pdf.text_run_at(0, (120, 195))
        self.pdf.replace_text(run, "Judul Baru")
        new = self.pdf.text_run_at(0, (120, 195))
        self.assertEqual(new.text, "Judul Baru")
        self.assertEqual(new.angle, run.angle)
        self.assertAlmostEqual(new.origin[0], run.origin[0], delta=0.5)

    def test_change_style(self):
        run = self.pdf.text_runs(0)[0]
        self.pdf.replace_text(run, "Tebal", "Times New Roman", 16, 20)
        new = next(r for r in self.pdf.text_runs(0) if r.text == "Tebal")
        self.assertIn("Bold", new.font)
        self.assertAlmostEqual(new.size, 20, delta=0.1)

    def test_match_font_and_ocr(self):
        from core import load_font, system_font

        for name, style in (("Arial", 0), ("Arial", 16), ("Times New Roman", 0), ("Calibri", 2)):
            text = "Peraturan Presiden Nomor 86"
            with pymupdf.open() as src:
                page = src.new_page(width=400, height=120)
                writer = pymupdf.TextWriter(page.rect)
                writer.append((30, 60), text, font=load_font(system_font(name, style)), fontsize=12)
                writer.write_text(page)
                pix = page.get_pixmap(dpi=200)
            self.pdf = PdfDoc()
            page = self.pdf.doc.new_page(width=400, height=120)
            page.insert_image(page.rect, pixmap=pix)
            found, box = self.pdf.ocr_lines(0)[0]
            self.assertEqual(found, text)
            area = self.pdf.scan_area(0, tuple(box + (-1, -1, 1, 1)))
            family, got, size = self.pdf.match_font(0, area, found)
            self.assertEqual((family, got), (name, style))
            self.assertAlmostEqual(size, 12, delta=0.5)
        self.assertEqual(self.pdf.ocr(), 1)
        self.assertTrue(self.pdf.search("Presiden"))
        self.assertEqual(self.pdf.text_runs(0), [])  # lapisan OCR tidak dianggap teks biasa

    def test_page_layout_tools(self):
        self.pdf.stamp("BPS-{n}", "br", start=7, digits=6)
        self.assertIn("BPS-000008", self.pdf.doc[1].get_text())
        self.pdf.replace_page(0, str(self.dir / "b.pdf"))
        self.assertEqual([t[:2] for t in texts(self.pdf)], ["B1", "A2"])
        self.pdf.add_link(0, (72, 80, 200, 110), "bps.go.id")
        self.assertEqual(self.pdf.doc[0].get_links()[0]["uri"], "https://bps.go.id")
        self.pdf.rotate([0], 90)
        self.pdf.crop(0, (100, 50, 400, 350), [0])
        self.assertAlmostEqual(self.pdf.doc[0].rect.width, 300, delta=0.1)
        self.pdf.crop(0, (50, 50, 200, 150), [0])  # potong kedua kali
        self.assertAlmostEqual(self.pdf.doc[0].rect.height, 100, delta=0.1)

    def test_excel_and_images(self):
        from openpyxl import load_workbook

        page = self.pdf.doc[0]
        for y in (200, 230, 260):
            page.draw_line((72, y), (300, y))
        for x in (72, 180, 300):
            page.draw_line((x, 200), (x, 260))
        for x, y, t in ((80, 220, "Kode"), (190, 220, "Nama"), (80, 250, "01"), (190, 250, "=Beras")):
            page.insert_text((x, y), t)
        target = str(self.dir / "a.xlsx")
        self.pdf.export_excel(target)
        sheet = load_workbook(target)["Halaman 1"]
        cells = [[c.value for c in row] for row in sheet.iter_rows()]
        self.assertIn(["Kode", "Nama"], cells)
        self.assertIn(["01", "=Beras"], cells)
        page.insert_image((300, 300, 400, 400), pixmap=page.get_pixmap())
        self.assertEqual(len(self.pdf.extract_images(str(self.dir), "x")), 1)

    def test_copy_paste_duplicate(self):
        data = self.pdf.copy_pages([1, 0])
        other = PdfDoc()
        other.paste_pages(data, 0)  # ke dokumen kosong
        self.assertEqual(texts(other), ["A1", "A2"])
        self.pdf.paste_pages(data, 1)
        self.assertEqual(texts(self.pdf), ["A1", "A1", "A2", "A2"])
        self.pdf.undo()
        self.assertEqual(len(self.pdf), 2)

    def test_set_page_size(self):
        import numpy as np

        def ink(page):
            pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
            dark = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, : pix.width] < 128
            ys, xs = np.nonzero(dark.any(1))[0], np.nonzero(dark.any(0))[0]
            return [int(v) for v in (xs[0], ys[0], xs[-1], ys[-1])]

        for rotation in (0, 90, 180, 270):
            make_pdf(self.dir / "s.pdf", ["Ukuran"], rotation)
            self.pdf.open(str(self.dir / "s.pdf"))
            self.pdf.add_link(0, (72, 80, 200, 110), "bps.go.id")
            before = ink(self.pdf.doc[0])
            self.pdf.set_page_size([0], 420, 595)  # A5
            page = self.pdf.doc[0]
            self.assertEqual(page.rotation, rotation)
            landscape = rotation in (90, 270)
            self.assertAlmostEqual(page.rect.width, 595 if landscape else 420, delta=0.5)
            self.assertAlmostEqual(page.rect.height, 420 if landscape else 595, delta=0.5)
            scale = 420 / 595  # halaman A4 diperkecil ke A5, arah tetap
            for got, was in zip(ink(page), before):
                self.assertAlmostEqual(got, was * scale, delta=2)
            self.assertEqual(len(page.get_links()), 1)

    def test_ocr_selected_pages_only(self):
        with pymupdf.open() as src:
            page = src.new_page(width=300, height=100)
            page.insert_text((20, 60), "Halaman Scan", fontsize=20)
            pix = page.get_pixmap(dpi=200)
        self.pdf = PdfDoc()
        for _ in range(2):
            self.pdf.doc.new_page(width=300, height=100).insert_image(pymupdf.Rect(0, 0, 300, 100), pixmap=pix)
        self.assertEqual(self.pdf.ocr(pages=[1]), 1)
        self.assertEqual(self.pdf.doc[0].get_text().strip(), "")
        self.assertIn("Scan", self.pdf.doc[1].get_text())

    def test_redact_pages_and_markup_check(self):
        self.assertFalse(self.pdf.has_markup([0, 1]))
        self.pdf.add_note(1, (100, 300), "catatan")
        self.assertFalse(self.pdf.has_markup([0]))
        self.assertTrue(self.pdf.has_markup([0, 1]))
        self.pdf.redact_pages([0])
        self.assertEqual(self.pdf.doc[0].get_text().strip(), "")
        self.assertIn("A2", self.pdf.doc[1].get_text())

    def test_movable_image(self):
        import numpy as np
        from PIL import Image

        # kiri transparan, kanan merah: ketahuan bila terbalik atau tidak tembus pandang
        picture = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
        picture.paste((255, 0, 0, 255), (50, 0, 100, 50))
        picture.save(self.dir / "ttd.png")

        def red(page):
            pix = page.get_pixmap(alpha=False)
            a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(int)
            ys, xs = np.nonzero((a[..., 0] > 200) & (a[..., 1] < 80))
            return [int(v) for v in (xs.min(), ys.min(), xs.max(), ys.max())]

        for rotation in (0, 90, 180, 270):
            make_pdf(self.dir / "m.pdf", ["X"], rotation)
            self.pdf.open(str(self.dir / "m.pdf"))
            xref = self.pdf.add_image(0, (200, 200, 400, 300), str(self.dir / "ttd.png"))
            for got, want in zip(red(self.pdf.doc[0]), (300, 200, 399, 299)):
                self.assertAlmostEqual(got, want, delta=2)
            self.pdf.move_image(0, xref, (100, 300, 200, 350))
            saved = str(self.dir / f"m{rotation}.pdf")
            self.pdf.save(saved)
            self.pdf.open(saved)  # tetap bisa digeser setelah disimpan
            (xref, box), = self.pdf.images(0)
            for got, want in zip(box, (100, 300, 200, 350)):
                self.assertAlmostEqual(got, want, delta=0.5)
            for got, want in zip(red(self.pdf.doc[0]), (150, 300, 199, 349)):
                self.assertAlmostEqual(got, want, delta=2)
            self.pdf.delete_image(0, xref)
            self.assertEqual(self.pdf.images(0), [])
            self.pdf.undo()
            self.assertEqual(len(self.pdf.images(0)), 1)
            self.pdf.redact(0, (90, 290, 210, 360))  # sensor ikut membuang gambar
            self.assertEqual(self.pdf.images(0), [])

    def test_move_embedded_image(self):
        from PIL import Image

        picture = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
        picture.paste((255, 0, 0, 255), (50, 0, 100, 50))
        picture.save(self.dir / "cap.png")
        for rotation in (0, 90, 180, 270):
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((72, 100), "Tanda tangan", fontsize=14)
                page.insert_image((60, 80, 260, 180), filename=str(self.dir / "cap.png"))
                page.insert_image((300, 400, 500, 500), filename=str(self.dir / "cap.png"))  # sama, dipakai dua kali
                page.set_rotation(rotation)
                doc.save(self.dir / "e.pdf")
            self.pdf.open(str(self.dir / "e.pdf"))
            before = self.pdf.doc[0].get_pixmap().samples
            (key, box), (_, other) = self.pdf.content_images(0)
            # pindah ke tempat yang sama: tampilan tidak boleh berubah
            xref = self.pdf.move_image(0, key, tuple(box))
            after = self.pdf.doc[0].get_pixmap().samples
            differ = sum(1 for a, b in zip(before, after) if abs(a - b) > 60)
            self.assertLess(differ, len(before) * 0.001)
            self.assertEqual(len(self.pdf.content_images(0)), 1)  # hanya satu yang diangkat
            self.assertEqual([tuple(map(round, r)) for _, r in self.pdf.content_images(0)], [tuple(map(round, other))])
            self.assertIn("Tanda tangan", self.pdf.doc[0].get_text().replace("\xa0", " "))
            self.pdf.move_image(0, xref, (20, 20, 70, 45))
            self.assertAlmostEqual(self.pdf.images(0)[0][1].width, 50, delta=25)
            self.pdf.undo()
            self.pdf.undo()
            self.assertEqual(len(self.pdf.content_images(0)), 2)
            self.pdf.delete_image(0, self.pdf.content_images(0)[1][0])
            self.assertEqual(len(self.pdf.content_images(0)), 1)

    def test_lift_image_with_unusual_mask(self):
        import numpy as np

        width, height = 120, 80
        alpha = np.zeros((height, width), np.uint8)
        alpha[20:60, 30:90] = 255

        def view(page):
            return np.frombuffer(page.get_pixmap(alpha=False).samples, np.uint8).astype(int)

        kinds = {
            "/DeviceRGB": bytes((150, 80, 200)),
            "/DeviceGray": bytes((90,)),
            "/DeviceCMYK": bytes((60, 150, 0, 20)),
        }
        for space, color in kinds.items():
            for step in (1, 2):  # topeng seukuran gambar, atau separuhnya
                mask_data = alpha[::step, ::step]
                self.pdf = PdfDoc()
                doc = self.pdf.doc
                page = doc.new_page(width=300, height=200)
                xref = page.insert_image((60, 50, 180, 130), pixmap=page.get_pixmap())
                mask = doc.get_new_xref()
                size = "<< /Type /XObject /Subtype /Image /BitsPerComponent 8 /Width %d /Height %d /ColorSpace %s >>"
                doc.update_object(mask, size % (mask_data.shape[1], mask_data.shape[0], "/DeviceGray"))
                doc.update_stream(mask, mask_data.tobytes())
                doc.update_object(xref, (size % (width, height, space))[:-2] + "/SMask %d 0 R >>" % mask)
                doc.update_stream(xref, color * (width * height))
                before = view(doc[0])
                (key, box), = self.pdf.content_images(0)
                self.pdf.move_image(0, key, tuple(box))
                changed = (np.abs(view(self.pdf.doc[0]) - before) > 40).mean()
                self.assertLess(changed, 0.005, (space, step))

    def test_scan_background_is_not_movable(self):
        page = self.pdf.doc[0]
        page.insert_image(page.rect, pixmap=page.get_pixmap())
        self.assertEqual(self.pdf.content_images(0), [])

    def test_export_pptx(self):
        from pptx import Presentation

        self.pdf.rotate([1], 90)
        target = str(self.dir / "a.pptx")
        self.pdf.export_pptx(target)
        deck = Presentation(target)
        self.assertEqual(len(deck.slides), 2)
        for slide in deck.slides:
            picture = slide.shapes[0]
            self.assertLessEqual(picture.left + picture.width, deck.slide_width)
            self.assertLessEqual(picture.top + picture.height, deck.slide_height)

    def test_redact_removes_notes_and_fields(self):
        for whole_page in (False, True):
            self.pdf.open(str(self.dir / "a.pdf"))
            page = self.pdf.doc[0]
            page.add_text_annot((100, 200), "RAHASIA-CATATAN")
            field = pymupdf.Widget()
            field.field_type, field.field_name = pymupdf.PDF_WIDGET_TYPE_TEXT, "nik"
            field.rect, field.field_value = pymupdf.Rect(80, 260, 250, 280), "RAHASIA-ISIAN"
            page.add_widget(field)
            if whole_page:
                self.pdf.redact_pages([0])
            else:
                self.pdf.redact(0, (50, 180, 350, 300))
            saved = str(self.dir / "r.pdf")
            self.pdf.save(saved)
            with pymupdf.open(saved) as doc:  # tidak boleh tersisa di objek mana pun
                for xref in range(1, doc.xref_length()):
                    raw = doc.xref_object(xref).encode() + (doc.xref_stream(xref) or b"")
                    self.assertNotIn(b"RAHASIA", raw)

    def test_edit_slightly_tilted_text(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            origin = pymupdf.Point(72, 200)
            page.insert_text(origin, "agak miring", fontsize=14, morph=(origin, pymupdf.Matrix(1)))
            doc.save(self.dir / "t.pdf")
        self.pdf.open(str(self.dir / "t.pdf"))
        self.pdf.replace_text(self.pdf.text_runs(0)[0], "sudah lurus")
        self.assertIn("sudah lurus", self.pdf.doc[0].get_text().replace("\xa0", " "))

    def test_ocr_scan_with_page_number(self):
        pix = self.pdf.doc[0].get_pixmap(dpi=200)
        self.pdf = PdfDoc()
        page = self.pdf.doc.new_page()
        page.insert_image(page.rect, pixmap=pix)
        self.pdf.stamp("{n} / {total}")
        self.assertEqual(self.pdf.ocr(), 1)
        self.assertTrue(self.pdf.search("baris bawah"))
        self.assertEqual(self.pdf.doc[0].get_text().count("1 / 1"), 1)
        self.assertEqual(self.pdf.ocr(), 0)  # tidak dobel

    def test_edit_keeps_link(self):
        self.pdf.add_link(0, (70, 85, 200, 105), "bps.go.id")
        self.pdf.replace_text(self.pdf.text_runs(0)[0], "B9")
        self.assertEqual([x["uri"] for x in self.pdf.doc[0].get_links()], ["https://bps.go.id"])

    def test_bookmarks_survive(self):
        self.pdf.doc.set_toc([[1, "Bab 1", 1], [1, "Bab 2", 2]])
        with pymupdf.open(self.dir / "b.pdf") as doc:
            doc.set_toc([[1, "Lampiran", 1]])
            doc.save(self.dir / "toc.pdf")
        self.pdf.append([str(self.dir / "toc.pdf")])
        expected = [[1, "Bab 1", 1], [1, "Bab 2", 2], [1, "Lampiran", 3]]
        self.assertEqual(self.pdf.doc.get_toc(), expected)
        self.pdf.set_page_size([0, 2], 420, 595)
        self.assertEqual(self.pdf.doc.get_toc(), expected)

    def test_undo_memory_limit(self):
        with unittest.mock.patch("core.MAX_UNDO_BYTES", 1):
            self.pdf.rotate([0], 90)
            self.pdf.rotate([0], 90)
        self.assertEqual(len(self.pdf._undo), 1)

    def test_extract_and_split_keep_password(self):
        self.pdf.set_password("kunci")
        self.pdf.extract([0], str(self.dir / "e.pdf"))
        files = self.pdf.split(str(self.dir), 1, "s")
        for path in [str(self.dir / "e.pdf"), *files]:
            with pymupdf.open(path) as doc:
                self.assertTrue(doc.needs_pass)

    def test_no_half_finished_output(self):
        (self.dir / "s_002.pdf").write_bytes(b"")
        (self.dir / "i_002.png").write_bytes(b"")
        with self.assertRaises(FileExistsError):
            self.pdf.split(str(self.dir), 1, "s")
        with self.assertRaises(FileExistsError):
            self.pdf.export_images(str(self.dir), "i")
        self.assertFalse((self.dir / "s_001.pdf").exists())
        self.assertFalse((self.dir / "i_001.png").exists())

    def test_wrong_password_message(self):
        self.pdf.set_password("kunci")
        self.pdf.save(str(self.dir / "locked.pdf"))
        other = PdfDoc()
        with self.assertRaisesRegex(ValueError, "Password salah"):
            other.append([str(self.dir / "locked.pdf")], password_for=lambda _: "salah")

    def test_ranges(self):
        self.assertEqual(parse_ranges("1-3, 5", 5), [0, 1, 2, 4])
        self.assertEqual(parse_ranges("3-1", 5), [2, 1, 0])
        with self.assertRaises(ValueError):
            parse_ranges("9", 5)


if __name__ == "__main__":
    unittest.main()
