"""Uji antarmuka tanpa layar: python test_app.py"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pymupdf

import app

qt = app.QApplication.instance() or app.QApplication([])


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        with pymupdf.open() as doc:
            for n in range(3):
                doc.new_page().insert_text((72, 100), f"teks lama {n}", fontsize=14)
            doc.save(self.dir / "a.pdf")
        self.window = app.MainWindow()
        self.window.open_path(str(self.dir / "a.pdf"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_compress_keeps_pending_edit_unsaved(self):
        w = self.window
        w.set_tool("edit")
        w.start_edit(w.view.targets[0])
        w.editor.setText("teks BARU")
        target = (str(self.dir / "kecil.pdf"), "")
        with patch.object(app.QFileDialog, "getSaveFileName", return_value=target):
            w.compress()
        self.assertTrue(w.pdf.dirty)

    def test_thumbnails_are_drawn_later(self):
        w = self.window
        while w.thumb_queue:
            w.render_thumbs()
        picture = w.thumbs.item(2).icon().pixmap(w.thumbs.iconSize()).toImage()
        dark = any(
            picture.pixelColor(x, y).lightness() < 200
            for x in range(picture.width())
            for y in range(picture.height())
        )
        self.assertTrue(dark)
        w.guard(lambda: w.pdf.delete([0]))
        self.assertEqual((w.thumbs.count(), len(w.thumb_queue)), (2, 2))


if __name__ == "__main__":
    unittest.main()
