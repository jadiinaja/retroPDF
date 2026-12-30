"""retroPDF - antarmuka."""

import os
import sys
import traceback
from pathlib import Path

import pymupdf
from PySide6.QtCore import QEventLoop, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QRubberBand,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QToolBar,
)

from core import IMAGE_EXT, PdfDoc, parse_ranges

PDF_FILTER = "PDF (*.pdf)"
IMAGE_FILTER = "Gambar (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)"
ANY_FILTER = "PDF dan gambar (*.pdf *.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)"

# id, label, butuh seret kotak
TOOLS = [
    ("view", "Lihat", False),
    ("edit", "Edit teks", False),
    ("text", "Tambah teks", False),
    ("highlight", "Stabilo", True),
    ("underline", "Garis bawah", True),
    ("strikeout", "Coret", True),
    ("note", "Catatan", False),
    ("box", "Kotak", True),
    ("redact", "Sensor", True),
    ("image", "Gambar/TTD", True),
    ("form", "Isi formulir", False),
]


def to_qpixmap(page, zoom: float) -> QPixmap:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(img.copy())


def find_tessdata() -> str | None:
    candidates = [
        os.environ.get("TESSDATA_PREFIX"),
        r"C:\Program Files\Tesseract-OCR\tessdata",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tessdata"),
    ]
    return next((c for c in candidates if c and Path(c).is_dir()), None)


class PageView(QLabel):
    clicked = Signal(float, float)
    dragged = Signal(float, float, float, float)

    def __init__(self):
        super().__init__()
        self.zoom = 1.0
        self.drag_mode = False
        self.start: QPoint | None = None
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.pixmap().isNull():
            return
        self.start = event.position().toPoint()
        if self.drag_mode:
            self.band.setGeometry(QRect(self.start, QSize()))
            self.band.show()

    def mouseMoveEvent(self, event):
        if self.drag_mode and self.start is not None:
            self.band.setGeometry(QRect(self.start, event.position().toPoint()).normalized())

    def mouseReleaseEvent(self, event):
        if self.start is None:
            return
        end = event.position().toPoint()
        start, self.start = self.start, None
        self.band.hide()
        z = self.zoom
        if not self.drag_mode:
            self.clicked.emit(end.x() / z, end.y() / z)
            return
        r = QRect(start, end).normalized()
        if r.width() > 3 and r.height() > 3:
            self.dragged.emit(r.left() / z, r.top() / z, r.right() / z, r.bottom() / z)


class Thumbnails(QListWidget):
    reordered = Signal(list)

    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setIconSize(QSize(120, 160))
        self.setSpacing(6)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setMovement(QListView.Movement.Snap)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dropEvent(self, event):
        # pindahkan sendiri agar urutan item selalu sama dengan urutan baru
        target = self.indexAt(event.position().toPoint()).row()
        moving = sorted(self.row(i) for i in self.selectedItems())
        order = [self.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.count())]
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        if not moving or target in moving:
            return
        picked = [order[i] for i in moving]
        rest = [p for i, p in enumerate(order) if i not in moving]
        if target < 0:
            at = len(rest)
        else:
            at = rest.index(order[target]) + (1 if target > moving[0] else 0)
        self.reordered.emit(rest[:at] + picked + rest[at:])


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.pdf = PdfDoc()
        self.page = 0
        self.tool = "view"
        self.zoom = 1.3
        self.hits: list = []
        self.hit_index = 0
        self.needle = ""
        self.setAcceptDrops(True)
        self.resize(1200, 800)

        self.thumbs = Thumbnails()
        self.thumbs.currentRowChanged.connect(self.go_to)
        self.thumbs.reordered.connect(lambda order: self.guard(lambda: self.pdf.reorder(order)))
        self.view = PageView()
        self.view.clicked.connect(self.on_click)
        self.view.dragged.connect(self.on_drag)
        scroll = QScrollArea()
        scroll.setWidget(self.view)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { background: #555 }")
        split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(scroll)
        split.setSizes([180, 1000])
        self.setCentralWidget(split)

        self.build_actions()
        self.refresh()

    # ---------- menu ----------
    def action(self, menu, label, slot, shortcut=None, bar=None):
        act = QAction(label, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda _=False: slot())
        menu.addAction(act)
        if bar is not None:
            bar.addAction(act)
        return act

    def build_actions(self):
        main = QToolBar("Utama")
        self.addToolBar(main)
        m = self.menuBar().addMenu("&Berkas")
        self.action(m, "Buka...", self.open_dialog, "Ctrl+O", main)
        self.action(m, "Simpan", self.save, "Ctrl+S", main)
        self.action(m, "Simpan sebagai...", self.save_as, "Ctrl+Shift+S")
        self.action(m, "Kompres dan simpan salinan...", self.compress)
        self.action(m, "Ekspor ke Word...", self.export_word)
        self.action(m, "Ekspor ke PowerPoint...", self.export_pptx)
        self.action(m, "Ekspor ke gambar...", self.export_images)
        self.action(m, "Ekspor teks...", self.export_text)
        self.action(m, "Cetak...", self.print_doc, "Ctrl+P")

        m = self.menuBar().addMenu("&Edit")
        self.action(m, "Urungkan", lambda: self.guard(self.pdf.undo), "Ctrl+Z", main)
        self.action(m, "Ulangi", lambda: self.guard(self.pdf.redo), "Ctrl+Y", main)
        self.action(m, "Cari...", self.find, "Ctrl+F")
        self.action(m, "Cari berikutnya", self.find_next, "F3")

        main.addSeparator()
        m = self.menuBar().addMenu("&Halaman")
        self.action(m, "Gabung (append) PDF/gambar...", self.append, "Ctrl+M", main)
        self.action(m, "Sisipkan berkas sebelum halaman ini...", self.insert_before)
        self.action(m, "Sisipkan halaman kosong", self.blank)
        self.action(m, "Hapus halaman terpilih", self.delete, "Del", main)
        self.action(m, "Putar kanan", lambda: self.rotate(90), "Ctrl+R", main)
        self.action(m, "Putar kiri", lambda: self.rotate(-90), "Ctrl+L")
        self.action(m, "Ekstrak halaman...", self.extract)
        self.action(m, "Pisah dokumen...", self.split)

        m = self.menuBar().addMenu("&Dokumen")
        self.action(m, "Watermark...", self.watermark)
        self.action(m, "Nomor halaman", lambda: self.guard(self.pdf.page_numbers))
        self.action(m, "Password...", self.password)
        self.action(m, "OCR (kenali teks hasil scan)", self.ocr)

        main.addSeparator()
        self.page_box = QSpinBox()
        self.page_box.setPrefix("Hal. ")
        self.page_box.valueChanged.connect(lambda v: self.go_to(v - 1))
        main.addWidget(self.page_box)
        m = self.menuBar().addMenu("&Tampilan")
        self.action(m, "Perbesar", lambda: self.set_zoom(self.zoom * 1.2), "Ctrl+=", main)
        self.action(m, "Perkecil", lambda: self.set_zoom(self.zoom / 1.2), "Ctrl+-", main)
        self.action(m, "Halaman sebelumnya", lambda: self.go_to(self.page - 1), "PgUp")
        self.action(m, "Halaman berikutnya", lambda: self.go_to(self.page + 1), "PgDown")

        self.addToolBarBreak()
        bar = QToolBar("Alat")
        self.addToolBar(bar)
        group = QActionGroup(self)
        for key, label, _ in TOOLS:
            act = QAction(label, self, checkable=True)
            act.setChecked(key == "view")
            act.triggered.connect(lambda _=False, k=key: self.set_tool(k))
            group.addAction(act)
            bar.addAction(act)

    # ---------- umum ----------
    def error(self, message: str):
        QMessageBox.warning(self, "retroPDF", message)

    def guard(self, func) -> bool:
        """Jalankan operasi, tampilkan galat, lalu gambar ulang."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        failure = None
        try:
            func()
        except Exception as exc:
            failure = str(exc) or type(exc).__name__
        finally:
            QApplication.restoreOverrideCursor()
        self.hits = []
        self.refresh()
        if failure:
            self.error(failure)
        return failure is None

    def need_doc(self) -> bool:
        if len(self.pdf):
            return True
        self.error("Buka berkas PDF dulu.")
        return False

    def selected(self) -> list[int]:
        rows = sorted(self.thumbs.row(i) for i in self.thumbs.selectedItems())
        return rows or [self.page]

    def refresh(self):
        n = len(self.pdf)
        self.page = max(0, min(self.page, n - 1))
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        for i in range(n):
            page = self.pdf.doc[i]
            zoom = 120 / max(page.rect.width, page.rect.height * 0.75)
            item = QListWidgetItem(QIcon(to_qpixmap(page, zoom)), str(i + 1))
            item.setData(Qt.ItemDataRole.UserRole, i)
            self.thumbs.addItem(item)
        if n:
            self.thumbs.setCurrentRow(self.page)
        self.thumbs.blockSignals(False)
        self.page_box.blockSignals(True)
        self.page_box.setRange(1 if n else 0, n)
        self.page_box.setSuffix(f" / {n}")
        self.page_box.setValue(self.page + 1 if n else 0)
        self.page_box.blockSignals(False)
        name = Path(self.pdf.path).name if self.pdf.path else "Tanpa judul"
        self.setWindowTitle(f"{'* ' if self.pdf.dirty else ''}{name} - retroPDF")
        self.render()

    def render(self):
        if not len(self.pdf):
            self.view.setPixmap(QPixmap())
            self.view.setText("Seret berkas PDF ke sini, atau tekan Ctrl+O")
            return
        pixmap = to_qpixmap(self.pdf.doc[self.page], self.zoom)
        if self.hits and self.hits[self.hit_index][0] == self.page:
            r = self.hits[self.hit_index][1] * pymupdf.Matrix(self.zoom, self.zoom)
            painter = QPainter(pixmap)
            painter.fillRect(int(r.x0), int(r.y0), int(r.width), int(r.height), QColor(255, 140, 0, 110))
            painter.end()
        self.view.zoom = self.zoom
        self.view.setPixmap(pixmap)

    def go_to(self, page: int):
        if not 0 <= page < len(self.pdf):
            return
        self.page = page
        if self.thumbs.currentRow() != page:
            self.thumbs.setCurrentRow(page)
        self.page_box.blockSignals(True)
        self.page_box.setValue(page + 1)
        self.page_box.blockSignals(False)
        self.render()

    def set_zoom(self, zoom: float):
        self.zoom = max(0.3, min(zoom, 5.0))
        self.render()

    def set_tool(self, key: str):
        self.tool = key
        self.view.drag_mode = next(t[2] for t in TOOLS if t[0] == key)
        self.view.setCursor(Qt.CursorShape.ArrowCursor if key == "view" else Qt.CursorShape.CrossCursor)
        hints = {
            "edit": "Klik teks yang ingin diubah",
            "text": "Klik posisi teks baru",
            "redact": "Seret kotak: isinya dihapus permanen",
            "image": "Seret kotak tempat gambar atau tanda tangan",
        }
        self.statusBar().showMessage(hints.get(key, ""))

    # ---------- alat ----------
    def on_click(self, x: float, y: float):
        if not len(self.pdf):
            return
        point, page = (x, y), self.page
        if self.tool == "edit":
            run = self.pdf.text_run_at(page, point)
            if not run:
                self.statusBar().showMessage(
                    "Tidak ada teks mendatar di sini. Untuk hasil scan, jalankan OCR dulu.", 5000
                )
                return
            text, ok = QInputDialog.getText(
                self, "Edit teks", "Teks:", QLineEdit.EchoMode.Normal, run.text
            )
            if ok and text != run.text:
                self.guard(lambda: self.pdf.replace_text(run, text))
        elif self.tool == "text":
            text, ok = QInputDialog.getMultiLineText(self, "Tambah teks", "Teks:")
            if ok and text:
                size, ok = QInputDialog.getInt(self, "Tambah teks", "Ukuran huruf:", 12, 4, 200)
                if ok:
                    self.guard(lambda: self.pdf.add_text(page, point, text, size))
        elif self.tool == "note":
            text, ok = QInputDialog.getMultiLineText(self, "Catatan", "Isi catatan:")
            if ok and text:
                self.guard(lambda: self.pdf.add_note(page, point, text))
        elif self.tool == "form":
            self.fill_field(page, point)

    def fill_field(self, page, point):
        field = self.pdf.widget_at(page, point)
        if not field:
            self.statusBar().showMessage("Tidak ada kolom formulir di sini.", 4000)
            return
        kind, ok = field["type"], True
        if kind == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
            value = field["value"] in (False, "Off", "", None)
        elif kind == pymupdf.PDF_WIDGET_TYPE_TEXT:
            value, ok = QInputDialog.getText(
                self, "Isi formulir", field["name"], QLineEdit.EchoMode.Normal, field["value"] or ""
            )
        elif kind in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
            choices = [c if isinstance(c, str) else c[-1] for c in field["choices"] or []]
            value, ok = QInputDialog.getItem(self, "Isi formulir", field["name"], choices, 0, False)
        else:
            self.error("Jenis kolom ini belum didukung.")
            return
        if ok:
            self.guard(lambda: self.pdf.set_widget(page, field["xref"], value))

    def on_drag(self, x0, y0, x1, y1):
        if not len(self.pdf):
            return
        rect, page = (x0, y0, x1, y1), self.page
        if self.tool in ("highlight", "underline", "strikeout"):
            found = []
            self.guard(lambda: found.append(self.pdf.markup(page, rect, self.tool)))
            if found == [False]:
                self.statusBar().showMessage("Tidak ada teks di area itu.", 4000)
        elif self.tool == "box":
            self.guard(lambda: self.pdf.add_box(page, rect))
        elif self.tool == "redact":
            answer = QMessageBox.question(
                self, "Sensor", "Hapus permanen isi di dalam kotak ini setelah disimpan?"
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.guard(lambda: self.pdf.redact(page, rect))
        elif self.tool == "image":
            path, _ = QFileDialog.getOpenFileName(self, "Pilih gambar", "", IMAGE_FILTER)
            if path:
                self.guard(lambda: self.pdf.add_image(page, rect, path))

    # ---------- berkas ----------
    def ask_password(self, path: str) -> str | None:
        text, ok = QInputDialog.getText(
            self, "Password", f"Password untuk {Path(path).name}:", QLineEdit.EchoMode.Password
        )
        return text if ok else None

    def confirm_discard(self) -> bool:
        if not (self.pdf.dirty and len(self.pdf)):
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            "retroPDF",
            "Simpan perubahan dulu?",
            buttons.Save | buttons.Discard | buttons.Cancel,
        )
        if answer == buttons.Save:
            return self.save()
        return answer == buttons.Discard

    def open_path(self, path: str):
        def run():
            try:
                self.pdf.open(path)
            except PermissionError as exc:
                if str(exc) != "password":
                    raise
                password = self.ask_password(path)
                if password is None:
                    return
                try:
                    self.pdf.open(path, password)
                except PermissionError:
                    raise ValueError("Password salah")
            self.page = 0

        self.guard(run)

    def open_dialog(self):
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Buka", "", ANY_FILTER)
        if path:
            self.open_path(path)

    def save(self) -> bool:
        if not self.need_doc():
            return False
        if not self.pdf.path:
            return self.save_as()
        return self.guard(lambda: self.pdf.save(self.pdf.path))

    def save_as(self) -> bool:
        if not self.need_doc():
            return False
        path, _ = QFileDialog.getSaveFileName(self, "Simpan sebagai", self.pdf.path or "", PDF_FILTER)
        return bool(path) and self.guard(lambda: self.pdf.save(path))

    def compress(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Simpan salinan terkompres", "", PDF_FILTER)
        if path:
            original, dirty = self.pdf.path, self.pdf.dirty

            def run():
                self.pdf.save(path, compress=True)
                self.pdf.path, self.pdf.dirty = original, dirty

            if self.guard(run):
                size = Path(path).stat().st_size / 1024
                self.statusBar().showMessage(f"Tersimpan, {size:,.0f} KB", 8000)

    def export_word(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Ekspor ke Word", "", "Word (*.docx)")
        if path and self.guard(lambda: self.pdf.export_word(path)):
            self.statusBar().showMessage("Ekspor Word selesai", 8000)

    def export_pptx(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Ekspor ke PowerPoint", "", "PowerPoint (*.pptx)")
        if path and self.guard(lambda: self.pdf.export_pptx(path)):
            self.statusBar().showMessage("Ekspor PowerPoint selesai", 8000)

    def stem(self) -> str:
        return Path(self.pdf.path).stem if self.pdf.path else "halaman"

    def export_images(self):
        if not self.need_doc():
            return
        folder = QFileDialog.getExistingDirectory(self, "Folder tujuan")
        if folder and self.guard(lambda: self.pdf.export_images(folder, self.stem())):
            self.statusBar().showMessage("Ekspor gambar selesai", 8000)

    def export_text(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Ekspor teks", "", "Teks (*.txt)")
        if path:
            self.guard(lambda: self.pdf.export_text(path))

    def print_doc(self):
        if not self.need_doc():
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, self)
        dialog.setMinMax(1, len(self.pdf))
        if not dialog.exec():
            return
        first, last = printer.fromPage() or 1, printer.toPage() or len(self.pdf)

        def run():
            painter = QPainter(printer)
            try:
                for n, i in enumerate(range(first - 1, last)):
                    if n:
                        printer.newPage()
                    pixmap = to_qpixmap(self.pdf.doc[i], 200 / 72)
                    area = painter.viewport()
                    size = pixmap.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
                    painter.drawPixmap(QRect(area.topLeft(), size), pixmap)
            finally:
                painter.end()

        self.guard(run)

    # ---------- halaman ----------
    def pick_files(self) -> list[str]:
        paths, _ = QFileDialog.getOpenFileNames(self, "Pilih berkas (urut sesuai nama)", "", ANY_FILTER)
        return paths

    def add_files(self, paths: list[str], at: int | None = None):
        self.guard(lambda: self.pdf.append(paths, at, self.ask_password))

    def append(self):
        paths = self.pick_files()
        if paths:
            self.add_files(paths)

    def insert_before(self):
        if self.need_doc():
            paths = self.pick_files()
            if paths:
                self.add_files(paths, self.page)

    def blank(self):
        self.guard(lambda: self.pdf.insert_blank(self.page + 1 if len(self.pdf) else 0))

    def delete(self):
        if self.need_doc():
            pages = self.selected()
            self.guard(lambda: self.pdf.delete(pages))

    def rotate(self, angle: int):
        if self.need_doc():
            pages = self.selected()
            self.guard(lambda: self.pdf.rotate(pages, angle))

    def extract(self):
        if not self.need_doc():
            return
        default = ",".join(str(i + 1) for i in self.selected())
        spec, ok = QInputDialog.getText(
            self, "Ekstrak", "Halaman (mis. 1-3,5):", QLineEdit.EchoMode.Normal, default
        )
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Simpan hasil ekstrak", "", PDF_FILTER)
        if path:
            self.guard(lambda: self.pdf.extract(parse_ranges(spec, len(self.pdf)), path))

    def split(self):
        if not self.need_doc():
            return
        every, ok = QInputDialog.getInt(self, "Pisah", "Jumlah halaman per berkas:", 1, 1, len(self.pdf))
        if not ok:
            return
        folder = QFileDialog.getExistingDirectory(self, "Folder tujuan")
        if folder and self.guard(lambda: self.pdf.split(folder, every, self.stem())):
            self.statusBar().showMessage("Dokumen sudah dipisah", 8000)

    # ---------- dokumen ----------
    def watermark(self):
        if not self.need_doc():
            return
        text, ok = QInputDialog.getText(self, "Watermark", "Teks watermark:")
        if ok and text:
            self.guard(lambda: self.pdf.watermark(text))

    def password(self):
        if not self.need_doc():
            return
        text, ok = QInputDialog.getText(
            self, "Password", "Password baru (kosongkan untuk menghapus):", QLineEdit.EchoMode.Password
        )
        if ok:
            self.guard(lambda: self.pdf.set_password(text))
            self.statusBar().showMessage("Berlaku setelah disimpan", 8000)

    def ocr(self):
        if not self.need_doc():
            return
        tessdata = find_tessdata()
        if not tessdata:
            self.error("OCR memerlukan Tesseract (gratis). Pasang Tesseract-OCR beserta data bahasa Indonesia.")
            return
        langs = [l for l in ("ind", "eng") if (Path(tessdata) / f"{l}.traineddata").exists()]
        if not langs:
            self.error(f"Data bahasa tidak ditemukan di {tessdata}")
            return

        def progress(i, total):
            self.statusBar().showMessage(f"OCR halaman {i + 1} dari {total}...")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

        self.guard(lambda: self.pdf.ocr(tessdata, "+".join(langs), progress))

    def find(self):
        if not self.need_doc():
            return
        text, ok = QInputDialog.getText(self, "Cari", "Teks:", QLineEdit.EchoMode.Normal, self.needle)
        if ok and text:
            self.needle = text
            self.hits = self.pdf.search(text)
            self.hit_index = -1
            if not self.hits:
                self.statusBar().showMessage("Tidak ditemukan", 4000)
                self.render()
            self.find_next()

    def find_next(self):
        if not self.hits:
            return
        self.hit_index = (self.hit_index + 1) % len(self.hits)
        self.statusBar().showMessage(f"Hasil {self.hit_index + 1} dari {len(self.hits)}")
        self.go_to(self.hits[self.hit_index][0])
        self.render()

    # ---------- jendela ----------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [
            u.toLocalFile()
            for u in event.mimeData().urls()
            if Path(u.toLocalFile()).suffix.lower() in IMAGE_EXT | {".pdf"}
        ]
        if not paths:
            return
        if len(self.pdf):
            self.add_files(paths)
        else:
            self.open_path(paths[0])
            if paths[1:] and len(self.pdf):
                self.add_files(paths[1:])

    def closeEvent(self, event):
        event.accept() if self.confirm_discard() else event.ignore()


def selftest(folder: str) -> int:
    """Dipakai untuk menguji hasil build: retroPDF.exe --selftest FOLDER."""
    pdf = PdfDoc()
    pdf.insert_blank(0)
    pdf.add_text(0, (72, 72), "uji retroPDF", 14)
    pdf.replace_text(pdf.text_run_at(0, (90, 84)), "uji berhasil")
    pdf.set_password("uji")
    pdf.save(os.path.join(folder, "uji.pdf"), compress=True)
    pdf.export_word(os.path.join(folder, "uji.docx"))
    pdf.export_pptx(os.path.join(folder, "uji.pptx"))
    window = MainWindow()
    window.pdf = pdf
    window.refresh()
    return 0


def main():
    app = QApplication(sys.argv)
    if sys.argv[1:2] == ["--selftest"]:
        try:
            sys.exit(selftest(sys.argv[2]))
        except Exception:
            Path(sys.argv[2], "galat.txt").write_text(traceback.format_exc(), encoding="utf-8")
            sys.exit(1)
    window = MainWindow()
    window.show()
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_file():
        window.open_path(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
