"""Uji operasi PDF: python test_core.py"""

import tempfile
import unittest
from pathlib import Path

import pymupdf

from core import PdfDoc, parse_ranges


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
        self.pdf.page_numbers()
        out = self.pdf.doc[0].get_text().replace("\xa0", " ")
        for expected in ("teks baru", "RAHASIA", "1 / 2"):
            self.assertIn(expected, out)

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

    def test_ranges(self):
        self.assertEqual(parse_ranges("1-3, 5", 5), [0, 1, 2, 4])
        self.assertEqual(parse_ranges("3-1", 5), [2, 1, 0])
        with self.assertRaises(ValueError):
            parse_ranges("9", 5)


if __name__ == "__main__":
    unittest.main()
