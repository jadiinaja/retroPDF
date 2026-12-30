"""retroPDF - antarmuka."""

import os
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PySide6.QtCore import QElapsedTimer, QEventLoop, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QRubberBand,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from core import FONT_CHOICES, IMAGE_EXT, PdfDoc, TextRun, parse_ranges, plain_family, risky_content, run_style, system_font
from ribbon import Ribbon, icon

PDF_FILTER = "PDF (*.pdf)"
IMAGE_FILTER = "Gambar (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)"
ANY_FILTER = "PDF dan gambar (*.pdf *.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)"

# alat yang bekerja dengan menyeret kotak
DRAG_TOOLS = {"edit", "highlight", "underline", "strikeout", "box", "redact", "image", "crop", "link"}

PAGE_SIZES = {
    "A3": (842, 1191), "A4": (595, 842), "A5": (420, 595),
    "Letter": (612, 792), "Legal": (612, 1008),
}


@dataclass
class DocState:
    """Satu dokumen yang terbuka di sebuah tab beserta posisi tampilannya."""

    pdf: PdfDoc
    page: int = 0
    zoom: float = 1.3


class DocTabs(QTabBar):
    middle_clicked = Signal(int)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            i = self.tabAt(event.position().toPoint())
            if i >= 0:
                self.middle_clicked.emit(i)
                return
        super().mouseReleaseEvent(event)


def to_qpixmap(page, zoom: float) -> QPixmap:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(img.copy())


def qt_font(family: str, style: int, pixels: float) -> QFont:
    """Font Qt dari berkas yang sama dengan yang dipakai menulis ke PDF."""
    path = str(system_font(family, style))
    if path not in _qt_families:
        names = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(path))
        _qt_families[path] = names[0] if names else "Arial"
    font = QFont(_qt_families[path])
    font.setBold(bool(style & 16))
    font.setItalic(bool(style & 2))
    font.setPixelSize(max(4, round(pixels)))
    return font


_qt_families: dict = {}


@dataclass
class Target:
    """Satu baris teks yang bisa diklik pada mode Edit teks."""

    text: str
    rect: pymupdf.Rect  # koordinat view
    run: TextRun | None = None  # None berarti tulisan pada gambar scan


class InlineEditor(QLineEdit):
    done = Signal(bool)  # True = terapkan, False = batal

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.done.emit(True)
        elif event.key() == Qt.Key.Key_Escape:
            self.done.emit(False)
        else:
            super().keyPressEvent(event)


class PageView(QLabel):
    clicked = Signal(float, float)
    dragged = Signal(float, float, float, float)
    object_changed = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.zoom = 1.0
        self.drag_mode = False
        self.start: QPoint | None = None
        self.pan_area: QScrollArea | None = None  # terisi saat alat Hand aktif
        self.targets: list[Target] = []
        self.objects: list[tuple] = []  # gambar yang bisa digeser: (nomor, kotak view)
        self.selected: int | None = None
        self.grab: tuple | None = None  # (sudut atau None, titik awal, kotak awal)
        self.live: pymupdf.Rect | None = None
        self.base_cursor = Qt.CursorShape.OpenHandCursor
        self.hover: Target | None = None
        self.setMouseTracking(True)
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.pixmap().isNull():
            return
        if self.objects or self.selected is not None:
            point = self.to_point(event)
            corner = self.corner_at(point)
            if not corner:
                # di mode Edit, klik pada tulisan tetap mengedit tulisan
                on_text = self.targets and self.target_at(point.x, point.y)
                self.selected = None if on_text else self.object_at(point)
            self.update()
            if self.selected is not None:
                self.grab = (corner, point, pymupdf.Rect(self.object_rect(self.selected)))
                return
        self.start = event.position().toPoint()
        self.grab_at = event.globalPosition().toPoint()
        if self.drag_mode:
            self.band.setGeometry(QRect(self.start, QSize()))
            self.band.show()

    def object_rect(self, xref):
        return next((r for x, r in self.objects if x == xref), None)

    def object_at(self, point) -> int | None:
        return next((x for x, r in reversed(self.objects) if r.contains(point)), None)

    def corner_at(self, point):
        """Sudut kotak terpilih yang berada di bawah penunjuk."""
        rect = self.object_rect(self.selected)
        if rect is None:
            return None
        reach = 8 / self.zoom
        for name, corner in (("tl", rect.tl), ("tr", rect.tr), ("bl", rect.bl), ("br", rect.br)):
            if abs(point.x - corner.x) <= reach and abs(point.y - corner.y) <= reach:
                return name
        return None

    def to_point(self, event) -> pymupdf.Point:
        p = event.position()
        return pymupdf.Point(p.x() / self.zoom, p.y() / self.zoom)

    def dragged_rect(self, point) -> pymupdf.Rect:
        corner, start, rect = self.grab
        limit = pymupdf.Rect(0, 0, self.width() / self.zoom, self.height() / self.zoom)
        if corner is None:  # geser, tetap di dalam halaman
            dx = min(max(point.x - start.x, -rect.x0), limit.x1 - rect.x1)
            dy = min(max(point.y - start.y, -rect.y0), limit.y1 - rect.y1)
            return rect + (dx, dy, dx, dy)
        # ubah ukuran dari sudut, perbandingan sisi tetap; sudut seberangnya diam
        anchor = {"tl": rect.br, "tr": rect.bl, "bl": rect.tr, "br": rect.tl}[corner]
        sx = -1 if corner[1] == "l" else 1
        sy = -1 if corner[0] == "t" else 1
        scale = max((point.x - anchor.x) * sx / rect.width, (point.y - anchor.y) * sy / rect.height)
        scale = max(scale, 12 / min(rect.width, rect.height))
        other = pymupdf.Point(anchor.x + sx * rect.width * scale, anchor.y + sy * rect.height * scale)
        return pymupdf.Rect(anchor, other).normalize()

    def paint_selection(self, painter):
        rect = self.object_rect(self.selected)
        if rect is None:
            return
        zoom = pymupdf.Matrix(self.zoom, self.zoom)
        old = (rect * zoom).irect
        shown = old
        if self.live is not None:
            shown = (self.live * zoom).irect
            painter.setOpacity(0.6)
            painter.drawPixmap(
                QRect(shown.x0, shown.y0, shown.width, shown.height),
                self.pixmap(),
                QRect(old.x0, old.y0, old.width, old.height),
            )
            painter.setOpacity(1)
        painter.setPen(QPen(QColor(26, 115, 232), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(shown.x0, shown.y0, shown.width, shown.height)
        painter.setBrush(QColor("white"))
        for x in (shown.x0, shown.x1):
            for y in (shown.y0, shown.y1):
                painter.drawRect(x - 4, y - 4, 8, 8)

    def target_at(self, x: float, y: float) -> Target | None:
        inside = [t for t in self.targets if t.rect.contains(pymupdf.Point(x, y))]
        return min(inside, key=lambda t: abs(t.rect), default=None)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.targets and self.selected is None:
            return
        painter = QPainter(self)
        self.paint_selection(painter)
        for target in self.targets:
            r = target.rect * pymupdf.Matrix(self.zoom, self.zoom)
            hovered = target is self.hover
            painter.setPen(QPen(QColor(26, 115, 232, 255 if hovered else 90), 1))
            painter.setBrush(QColor(26, 115, 232, 30) if hovered else Qt.BrushStyle.NoBrush)
            painter.drawRect(int(r.x0) - 2, int(r.y0) - 1, int(r.width) + 4, int(r.height) + 2)
        painter.end()

    def mouseMoveEvent(self, event):
        if self.grab:
            self.live = self.dragged_rect(self.to_point(event))
            self.update()
            return
        if self.objects and self.start is None:
            point = self.to_point(event)
            corner = self.corner_at(point)
            if corner:
                shape = Qt.CursorShape.SizeFDiagCursor if corner in ("tl", "br") else Qt.CursorShape.SizeBDiagCursor
            elif self.object_at(point) is not None:
                shape = Qt.CursorShape.SizeAllCursor
            else:
                shape = self.base_cursor
            self.setCursor(shape)
        if self.pan_area and self.start is not None:
            now = event.globalPosition().toPoint()
            step, self.grab_at = now - self.grab_at, now
            across, down = self.pan_area.horizontalScrollBar(), self.pan_area.verticalScrollBar()
            across.setValue(across.value() - step.x())
            down.setValue(down.value() - step.y())
            return
        if self.targets and self.start is None:
            p = event.position()
            hover = self.target_at(p.x() / self.zoom, p.y() / self.zoom)
            if hover is not self.hover:
                self.hover = hover
                self.update()
        if self.drag_mode and self.start is not None:
            self.band.setGeometry(QRect(self.start, event.position().toPoint()).normalized())

    def mouseReleaseEvent(self, event):
        if self.grab:
            live, before = self.live, self.grab[2]
            self.grab = self.live = None
            self.update()
            if live is not None and max(abs(a - b) for a, b in zip(live, before)) > 1:
                self.object_changed.emit(self.selected, live)
            return
        if self.start is None:
            return
        end = event.position().toPoint()
        start, self.start = self.start, None
        self.band.hide()
        z = self.zoom
        r = QRect(start, end).normalized()
        if self.drag_mode and r.width() > 3 and r.height() > 3:
            self.dragged.emit(r.left() / z, r.top() / z, r.right() / z, r.bottom() / z)
        else:
            self.clicked.emit(end.x() / z, end.y() / z)


class PageScroll(QScrollArea):
    """Ctrl+roda = zoom; roda di ujung halaman = pindah halaman."""

    def __init__(self, window):
        super().__init__()
        self.owner = window

    def wheelEvent(self, event):
        delta, bar = event.angleDelta().y(), self.verticalScrollBar()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.owner.set_zoom(self.owner.zoom * (1.1 if delta > 0 else 1 / 1.1))
        elif delta < 0 and bar.value() == bar.maximum() and self.owner.page + 1 < len(self.owner.pdf):
            self.owner.go_to(self.owner.page + 1)
            bar.setValue(bar.minimum())
        elif delta > 0 and bar.value() == bar.minimum() and self.owner.page > 0:
            self.owner.go_to(self.owner.page - 1)
            bar.setValue(bar.maximum())
        else:
            super().wheelEvent(event)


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
        self.docs = [DocState(self.pdf)]
        self.cur = 0
        self.page_clip: bytes | None = None
        self.clip_locked = False  # halaman yang disalin berasal dari dokumen ber-password
        self.thumb_width = 120
        self.crop_scope: list[int] | None = None
        self.page = 0
        self.tool = "view"
        self.zoom = 1.3
        self.hits: list = []
        self.hit_index = 0
        self.needle = ""
        self.editor: InlineEditor | None = None
        self.edit_state: dict = {}
        self.target_cache: dict = {}
        self.thumb_queue: list[int] = []  # thumbnail yang belum digambar
        self.thumb_owner: PdfDoc | None = None
        self.thumb_timer = QTimer(self)
        self.thumb_timer.timeout.connect(self.render_thumbs)
        self.setAcceptDrops(True)
        self.resize(1200, 800)

        self.thumbs = Thumbnails()
        self.thumbs.setStyleSheet("QListWidget { background: #dfe6eb }")
        self.thumbs.currentRowChanged.connect(self.go_to)
        self.thumbs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(self.thumb_menu)
        self.thumbs.reordered.connect(lambda order: self.guard(lambda: self.pdf.reorder(order)))
        self.view = PageView()
        self.view.clicked.connect(self.on_click)
        self.view.dragged.connect(self.on_drag)
        self.view.object_changed.connect(self.move_object)
        self.thumbs.itemClicked.connect(lambda _: self.deselect())
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.view_menu)
        scroll = self.scroll = PageScroll(self)
        scroll.setWidget(self.view)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        scroll.setStyleSheet("QScrollArea { background: #8796a3 } PageView { background: #8796a3; color: white }")
        split = self.split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(scroll)
        split.setSizes([180, 1000])

        self.build_actions()
        center = QWidget()
        column = QVBoxLayout(center)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.ribbon)
        column.addWidget(self.format_bar)
        self.tab_bar = DocTabs()
        self.tab_bar.setTabsClosable(True)
        self.tab_bar.setMovable(True)
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDocumentMode(True)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.tab_bar.addTab("Tanpa judul")
        self.tab_bar.setStyleSheet(
            "QTabBar { background: #e4eaee } "
            "QTabBar::tab { background: #d3dce3; color: #22313f; padding: 6px 12px; margin-right: 2px;"
            " border: 1px solid #b7c4cf; border-bottom: none; min-width: 110px; max-width: 240px }"
            "QTabBar::tab:selected { background: white }"
        )
        self.tab_bar.currentChanged.connect(self.on_tab_changed)
        self.tab_bar.tabCloseRequested.connect(self.close_tab)
        self.tab_bar.tabMoved.connect(self.on_tab_moved)
        self.tab_bar.middle_clicked.connect(self.close_tab)
        column.addWidget(self.tab_bar)
        column.addWidget(split, 1)
        self.setCentralWidget(center)
        self.refresh()

    # ---------- menu ----------
    def make(self, icon_name, label, slot, shortcut=None, tip="", lines=None) -> QAction:
        act = QAction(icon(icon_name), label, self)
        act.setIconText(lines or label)
        act.setData(icon_name)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.setToolTip((tip or label) + (f" ({shortcut})" if shortcut else ""))
        act.triggered.connect(lambda _=False: slot())
        self.addAction(act)
        return act

    def make_tool(self, key, icon_name, label, tip, lines=None) -> QAction:
        act = self.make(icon_name, label, lambda: self.set_tool(key), tip=tip, lines=lines)
        act.setCheckable(True)
        self.tool_group.addAction(act)
        self.tool_acts[key] = act
        return act

    def build_actions(self):
        mk, tool = self.make, self.make_tool
        self.tool_group = QActionGroup(self)
        self.tool_acts = {}

        open_ = mk("open", "Open", self.open_dialog, "Ctrl+O", "Buka berkas")
        save = mk("save", "Save", self.save, "Ctrl+S", "Simpan")
        save_as = mk("save", "Save As...", self.save_as, "Ctrl+Shift+S", "Simpan sebagai")
        print_ = mk("print", "Print", self.print_doc, "Ctrl+P", "Cetak")
        close = mk("delete", "Close", lambda: self.close_tab(self.cur), "Ctrl+W", "Tutup tab ini")
        mk("find", "Next Tab", lambda: self.step_tab(1), "Ctrl+Tab")
        mk("find", "Previous Tab", lambda: self.step_tab(-1), "Ctrl+Shift+Tab")
        undo = mk("undo", "Undo", lambda: self.guard(self.pdf.undo), "Ctrl+Z", "Urungkan")
        redo = mk("redo", "Redo", lambda: self.guard(self.pdf.redo), "Ctrl+Y", "Ulangi")
        find = mk("find", "Find", self.find, "Ctrl+F", "Cari teks; F3 untuk berikutnya")
        mk("find", "Find Next", self.find_next, "F3")
        mk("find", "Previous Page", lambda: self.go_to(self.page - 1), "PgUp")
        mk("find", "Next Page", lambda: self.go_to(self.page + 1), "PgDown")
        zoom_in = mk("zoom_in", "Zoom In", lambda: self.set_zoom(self.zoom * 1.2), "Ctrl+=", "Perbesar")
        zoom_out = mk("zoom_out", "Zoom Out", lambda: self.set_zoom(self.zoom / 1.2), "Ctrl+-", "Perkecil")
        zoom_fit = mk("compress", "Fit Width", self.fit_width, "Ctrl+0", "Pas selebar jendela")

        hand = tool("view", "hand", "Hand", "Geser halaman")
        edit = tool("edit", "edit", "Edit", "Klik tulisan lalu ketik langsung di halaman")
        text = tool("text", "text", "Type Text", "Tambah teks baru", "Type\nText")
        sign = tool("image", "sign", "Sign / Image", "Seret kotak untuk tanda tangan atau gambar", "Sign /\nImage")
        highlight = tool("highlight", "highlight", "Highlight", "Stabilo teks")
        underline = tool("underline", "underline", "Underline", "Garis bawah")
        strike = tool("strikeout", "strikeout", "Strikeout", "Coret teks")
        note = tool("note", "note", "Add Note", "Tambah catatan", "Add\nNote")
        box = tool("box", "box", "Rectangle", "Gambar kotak")
        redact = tool("redact", "redact", "Redact", "Hapus permanen isi di dalam kotak")
        form = tool("form", "form", "Fill Form", "Klik kolom formulir untuk mengisi", "Fill\nForm")
        crop = tool("crop", "crop", "Crop", "Seret area yang dipertahankan")
        link = tool("link", "link", "Link", "Seret kotak untuk membuat tautan")
        hand.setChecked(True)

        combine = mk("combine", "Combine", self.append, "Ctrl+M", "Gabung PDF/gambar di akhir dokumen")
        ins_file = mk("insert", "From File...", self.insert_before, tip="Sisipkan sebelum halaman ini")
        ins_blank = mk("insert", "Blank Page", self.blank, tip="Halaman kosong")
        insert = ("insert", "Insert", [ins_file, ins_blank])
        right = mk("rotate", "Rotate Right", lambda: self.rotate(90), "Ctrl+R")
        left = mk("rotate", "Rotate Left", lambda: self.rotate(-90), "Ctrl+L")
        rotate = ("rotate", "Rotate", [right, left])
        delete = mk("delete", "Delete", self.delete, "Del", "Hapus halaman terpilih")
        extract = mk("extract", "Extract", self.extract, tip="Ambil halaman menjadi berkas baru")
        replace = mk("replace", "Replace", self.replace_page, tip="Ganti halaman ini dengan berkas lain")
        split = mk("split", "Split", self.split, tip="Pisah dokumen")
        header = mk("header", "Header && Footer", self.header_footer, tip="Teks tepi atas/bawah", lines="Header &&\nFooter")
        watermark = mk("watermark", "Watermark", self.watermark)
        number = mk("number", "Page Number", self.page_numbers, tip="Nomor halaman", lines="Page\nNumber")
        bates = mk("bates", "Bates Number", self.bates, tip="Nomor urut berawalan", lines="Bates\nNumber")

        word = mk("word", "To Word", self.export_word, lines="To\nWord")
        excel = mk("excel", "To Excel", self.export_excel, lines="To\nExcel")
        ppt = mk("powerpoint", "To PowerPoint", self.export_pptx, lines="To\nPowerPoint")
        image = mk("image", "To Image", self.export_images, lines="To\nImage")
        plain = mk("plain", "To Plain Text", self.export_text)
        images = mk("extract", "Extract Images", self.extract_images)
        ocr = mk("scan", "OCR", self.ocr, tip="Kenali teks pada hasil scan")
        compress = mk("compress", "Optimize", self.compress, tip="Simpan salinan yang lebih kecil")
        password = mk("lock", "Password", self.password)
        about = mk("info", "About", self.about, tip="Tentang retroPDF")

        zoom = ("zoom_in", "Zoom", [zoom_in, zoom_out, zoom_fit])
        self.ribbon = Ribbon(
            [open_, save, save_as, compress, None, combine, None, print_, None, close],
            [open_, save, print_, undo, redo],
            [hand, edit, zoom],
            [
                ("Home", [
                    ("Tools", [text, sign], []),
                    ("Create", [combine], []),
                    ("Convert", [word, excel], []),
                    ("Review", [highlight], []),
                    ("Page Layout", [insert], [rotate, delete, extract]),
                    ("Document", [find, ocr], []),
                ]),
                ("Convert", [
                    ("Formats", [word, excel, ppt, image], [plain, images]),
                    ("Document", [ocr, compress], []),
                ]),
                ("Review", [("Markup", [highlight, note], [underline, strike, box])]),
                ("Page Layout", [
                    ("Pages", [insert, rotate, delete, crop], [extract, replace, split]),
                    ("Page Marks", [header, watermark, number, bates], []),
                    ("Navigation", [link], []),
                ]),
                ("Forms", [("Fill", [form], [])]),
                ("Erase", [("Erase", [redact], [])]),
                ("Protect", [("Security", [password, redact], [])]),
                ("Help", [("Help", [about], [])]),
            ],
        )

        self.format_bar = QWidget()
        row = QHBoxLayout(self.format_bar)
        row.setContentsMargins(12, 4, 12, 4)
        self.font_box = QComboBox()
        self.font_box.setMinimumWidth(160)
        self.size_box = QDoubleSpinBox()
        self.size_box.setRange(3, 200)
        self.size_box.setSingleStep(0.5)
        self.bold_act = QCheckBox("Bold")
        self.italic_act = QCheckBox("Italic")
        for widget in (QLabel("Font"), self.font_box, self.size_box, self.bold_act, self.italic_act):
            row.addWidget(widget)
        row.addStretch()
        self.font_box.currentTextChanged.connect(self.restyle)
        self.size_box.valueChanged.connect(self.restyle)
        self.bold_act.toggled.connect(self.restyle)
        self.italic_act.toggled.connect(self.restyle)
        self.format_bar.setEnabled(False)
        self.format_bar.hide()

        self.page_box = QSpinBox()
        self.page_box.setPrefix("Hal. ")
        self.page_box.valueChanged.connect(lambda v: self.go_to(v - 1))
        self.zoom_label = QLabel()
        self.statusBar().addPermanentWidget(self.page_box)
        self.statusBar().addPermanentWidget(self.zoom_label)

    def fit_width(self):
        if len(self.pdf):
            self.set_zoom((self.scroll.viewport().width() - 4) / self.pdf.doc[self.page].rect.width)

    def about(self):
        QMessageBox.about(
            self,
            "retroPDF",
            "<b>retroPDF</b><br>Editor PDF gratis, berlisensi AGPL-3.0.<br>"
            "Kode sumber: https://github.com/jadiinaja/retroPDF<br><br>"
            "Aplikasi independen, tidak berafiliasi dengan Nitro Software.",
        )

    # ---------- umum ----------
    def error(self, message: str):
        QMessageBox.warning(self, "retroPDF", message)

    def guard(self, func) -> bool:
        """Jalankan operasi, tampilkan galat, lalu gambar ulang."""
        self.finish_edit()
        self.thumb_timer.stop()  # jangan menggambar halaman yang sedang diubah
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
        self.target_cache.clear()
        self.view.selected = None
        n = len(self.pdf)
        self.page = max(0, min(self.page, n - 1))
        self.thumbs.blockSignals(True)
        # gambar lama dipakai sementara agar tidak berkedip
        old = []
        if self.thumb_owner is self.pdf:
            old = [self.thumbs.item(i).icon() for i in range(self.thumbs.count())]
        self.thumb_owner = self.pdf
        self.thumbs.clear()
        for i in range(n):
            if i < len(old):
                picture = old[i]
            else:
                rect, zoom = self.pdf.doc[i].rect, self.thumb_zoom(i)
                blank = QPixmap(max(1, round(rect.width * zoom)), max(1, round(rect.height * zoom)))
                blank.fill(Qt.GlobalColor.white)
                picture = QIcon(blank)
            item = QListWidgetItem(picture, str(i + 1))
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
        self.tab_bar.setTabText(self.cur, ("* " if self.pdf.dirty else "") + name.replace("&", "&&"))
        self.tab_bar.setTabToolTip(self.cur, self.pdf.path or "")
        self.render()
        # halaman di sekitar yang sedang dibuka digambar lebih dulu (diambil dari belakang)
        self.thumb_queue = sorted(range(n), key=lambda i: abs(i - self.page), reverse=True)
        self.thumb_timer.start(0)

    def thumb_zoom(self, i: int) -> float:
        rect = self.pdf.doc[i].rect
        return self.thumb_width / max(rect.width, rect.height * 0.75)

    def render_thumbs(self):
        """Gambar thumbnail sedikit demi sedikit agar antarmuka tetap tanggap."""
        clock = QElapsedTimer()
        clock.start()
        while self.thumb_queue and clock.elapsed() < 30:
            i = self.thumb_queue.pop()
            if i < min(self.thumbs.count(), len(self.pdf)):
                self.thumbs.item(i).setIcon(QIcon(to_qpixmap(self.pdf.doc[i], self.thumb_zoom(i))))
        if not self.thumb_queue:
            self.thumb_timer.stop()

    def render(self):
        if not len(self.pdf):
            self.view.setPixmap(QPixmap())
            self.view.setText("Seret berkas PDF ke sini, atau tekan Ctrl+O")
            self.view.adjustSize()
            return
        pixmap = to_qpixmap(self.pdf.doc[self.page], self.zoom)
        if self.hits and self.hits[self.hit_index][0] == self.page:
            r = self.hits[self.hit_index][1] * pymupdf.Matrix(self.zoom, self.zoom)
            painter = QPainter(pixmap)
            painter.fillRect(int(r.x0), int(r.y0), int(r.width), int(r.height), QColor(255, 140, 0, 110))
            painter.end()
        self.view.zoom = self.zoom
        self.zoom_label.setText(f"{self.zoom * 72 / 96:.0%}")
        self.view.setPixmap(pixmap)
        self.view.adjustSize()
        self.view.hover = None
        self.view.targets = self.targets() if self.tool == "edit" else []
        objects = self.pdf.images(self.page) if self.tool in ("view", "image", "edit") else []
        if self.tool == "edit":  # gambar yang sudah menyatu hanya bisa dipilih di mode Edit
            objects = self.pdf.content_images(self.page) + objects
        self.view.objects = objects
        if self.view.object_rect(self.view.selected) is None:
            self.view.selected = None
        self.view.update()

    def go_to(self, page: int):
        if not 0 <= page < len(self.pdf):
            return
        self.finish_edit()
        self.view.selected = None
        self.page = page
        if self.thumbs.currentRow() != page:
            self.thumbs.setCurrentRow(page)
        self.page_box.blockSignals(True)
        self.page_box.setValue(page + 1)
        self.page_box.blockSignals(False)
        self.render()

    def set_zoom(self, zoom: float):
        self.finish_edit()
        self.zoom = max(0.3, min(zoom, 5.0))
        self.render()

    def set_tool(self, key: str):
        self.finish_edit()
        self.tool = key
        if key != "crop":
            self.crop_scope = None
        self.view.drag_mode = key in DRAG_TOOLS
        self.view.pan_area = self.scroll if key == "view" else None
        cursors = {"view": Qt.CursorShape.OpenHandCursor, "edit": Qt.CursorShape.IBeamCursor}
        self.view.base_cursor = cursors.get(key, Qt.CursorShape.CrossCursor)
        self.view.setCursor(self.view.base_cursor)
        self.tool_acts[key].setChecked(True)
        self.format_bar.setVisible(key == "edit")
        hints = {
            "edit": "Klik tulisan lalu ketik (Enter = terapkan). Gambar/stempel: klik lalu seret atau tarik sudutnya",
            "text": "Klik posisi teks baru",
            "redact": "Seret kotak: isinya dihapus permanen",
            "image": "Klik atau seret kotak untuk menempel gambar/tanda tangan; setelah itu bisa digeser",
        }
        self.statusBar().showMessage(hints.get(key, ""))
        self.render()

    # ---------- alat ----------
    def on_click(self, x: float, y: float):
        if not len(self.pdf):
            return
        point, page = (x, y), self.page
        if self.tool == "edit":
            self.finish_edit()
            target = self.view.target_at(x, y)
            if target:
                self.start_edit(target)
            else:
                self.statusBar().showMessage(
                    "Tidak ada tulisan yang dikenali di sini. Seret kotak di sekeliling tulisannya.", 6000
                )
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
        elif self.tool == "image":
            self.place_image((x, y, x + 160, y + 160), centered_at=point)

    # ---------- edit langsung di halaman ----------
    def targets(self) -> list[Target]:
        """Baris teks pada halaman ini; halaman scan dikenali dengan OCR Windows."""
        page = self.page
        if page in self.target_cache:
            return self.target_cache[page]
        rotation = self.pdf.doc[page].rotation_matrix
        found = [
            Target(run.text, pymupdf.Rect(run.bbox) * rotation, run) for run in self.pdf.text_runs(page)
        ]
        if not found or self.pdf.is_scan(page):
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                typed = [t.rect for t in found]
                for text, box in self.pdf.ocr_lines(page):
                    if not any(abs(box & r) > 0.3 * abs(box) for r in typed if box.intersects(r)):
                        found.append(Target(text, box))
            except Exception as exc:
                self.statusBar().showMessage(f"OCR gagal: {exc}. Seret kotak di sekeliling tulisan.", 8000)
            finally:
                QApplication.restoreOverrideCursor()
        self.target_cache[page] = found
        return found

    def start_edit(self, target: Target):
        run, area = target.run, None
        if run:
            family, style, size = None, run_style(run), run.size
            origin = pymupdf.Point(run.origin) * self.pdf.doc[self.page].rotation_matrix
            left, baseline = origin.x, origin.y
            color, paper = QColor(run.color), QColor("white")
        else:
            area = self.pdf.scan_area(self.page, target.rect + (-1, -1, 1, 1))
            if not area:
                self.statusBar().showMessage("Tidak ada tulisan di dalam kotak itu.", 4000)
                return
            family, style, size = self.pdf.match_font(self.page, area, target.text)
            left, baseline = area.ink[0], area.baseline
            color, paper = QColor.fromRgbF(*area.color), QColor.fromRgbF(*area.background)
        self.edit_state = {
            "page": self.page, "target": target, "area": area, "left": left, "baseline": baseline,
            "width": target.rect.width,
        }
        for widget in (self.font_box, self.size_box, self.bold_act, self.italic_act):
            widget.blockSignals(True)
        self.font_box.clear()
        self.font_box.addItems((["Font asli"] if run else []) + FONT_CHOICES)
        self.font_box.setCurrentText(family or "Font asli")
        self.size_box.setValue(size)
        self.bold_act.setChecked(bool(style & 16))
        self.italic_act.setChecked(bool(style & 2))
        for widget in (self.font_box, self.size_box, self.bold_act, self.italic_act):
            widget.blockSignals(False)
        self.format_bar.setEnabled(True)
        self.edit_state["initial"] = self.edit_format()

        self.editor = InlineEditor(target.text, self.view)
        self.editor.setFrame(False)
        self.editor.setStyleSheet(
            f"color: {color.name()}; background: {paper.name()}; border: 1px solid #1a73e8; padding: 0"
        )
        self.editor.textChanged.connect(self.restyle)
        self.editor.done.connect(self.finish_edit)
        self.restyle()
        self.editor.show()
        self.editor.setFocus()

    def edit_format(self) -> tuple:
        family = self.font_box.currentText()
        style = (16 if self.bold_act.isChecked() else 0) | (2 if self.italic_act.isChecked() else 0)
        return (None if family == "Font asli" else family), style, self.size_box.value()

    def restyle(self, *_):
        """Samakan huruf, letak, dan lebar kotak isian dengan hasil akhirnya."""
        if not self.editor:
            return
        family, style, size = self.edit_format()
        state = self.edit_state
        if family is None:
            family = plain_family(state["target"].run.font)
        font = qt_font(family, style, size * self.zoom)
        self.editor.setFont(font)
        metrics = QFontMetrics(font)
        width = max(metrics.horizontalAdvance(self.editor.text()) + 16, int(state["width"] * self.zoom) + 8)
        self.editor.setGeometry(
            int(state["left"] * self.zoom) - 3,
            int(state["baseline"] * self.zoom) - metrics.ascent() - 1,
            width,
            metrics.height() + 2,
        )

    def finish_edit(self, apply: bool = True):
        """Tutup kotak isian; terapkan bila ada yang berubah."""
        if not self.editor:
            return
        editor, state = self.editor, self.edit_state
        self.editor = None
        text, chosen = editor.text(), self.edit_format()
        editor.hide()
        editor.deleteLater()
        self.format_bar.setEnabled(False)
        target, area = state["target"], state["area"]
        if not apply or (text == target.text and chosen == state["initial"]):
            return
        if not text and not target.text:
            return  # kotak hasil seretan yang dibiarkan kosong
        family, style, size = chosen
        if target.run:
            if size == state["initial"][2]:
                size = None
            self.guard(lambda: self.pdf.replace_text(target.run, text, family, style, size))
        else:
            self.guard(lambda: self.pdf.replace_scan(state["page"], area, text, family, style, size))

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
        if self.tool == "edit":
            self.finish_edit()
            self.start_edit(Target("", pymupdf.Rect(rect)))
        elif self.tool in ("highlight", "underline", "strikeout"):
            found = []
            self.guard(lambda: found.append(self.pdf.markup(page, rect, self.tool)))
            if found == [False]:
                self.statusBar().showMessage("Tidak ada teks di area itu.", 4000)
        elif self.tool == "box":
            self.guard(lambda: self.pdf.add_box(page, rect))
        elif self.tool == "crop":
            pages = self.crop_scope or self.selected()
            self.guard(lambda: self.pdf.crop(page, rect, pages))
        elif self.tool == "link":
            url, ok = QInputDialog.getText(self, "Tautan", "Alamat web:")
            if ok and url.strip():
                self.guard(lambda: self.pdf.add_link(page, rect, url.strip()))
        elif self.tool == "redact":
            answer = QMessageBox.question(
                self, "Sensor", "Hapus permanen isi di dalam kotak ini setelah disimpan?"
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.guard(lambda: self.pdf.redact(page, rect))
        elif self.tool == "image":
            self.place_image(rect)

    # ---------- gambar ----------
    def place_image(self, rect, centered_at=None):
        path, _ = QFileDialog.getOpenFileName(self, "Pilih gambar", "", IMAGE_FILTER)
        if not path:
            return
        if centered_at:
            x, y = centered_at
            rect = (x - 80, y - 80, x + 80, y + 80)
        added = []
        if self.guard(lambda: added.append(self.pdf.add_image(self.page, rect, path))):
            self.set_tool("view")
            self.select_object(added[0])
            self.statusBar().showMessage("Seret untuk memindah, tarik sudut untuk ukuran, Del untuk menghapus", 10000)

    def select_object(self, xref):
        self.view.selected = xref if self.view.object_rect(xref) is not None else None
        self.view.update()

    def deselect(self):
        self.view.selected = None
        self.view.update()

    def move_object(self, xref: int, rect):
        moved = []
        if self.guard(lambda: moved.append(self.pdf.move_image(self.page, xref, rect))):
            self.select_object(moved[0])

    def delete_object(self, xref: int):
        self.guard(lambda: self.pdf.delete_image(self.page, xref))

    # ---------- berkas ----------
    def ask_password(self, path: str) -> str | None:
        text, ok = QInputDialog.getText(
            self, "Password", f"Password untuk {Path(path).name}:", QLineEdit.EchoMode.Password
        )
        return text if ok else None

    def confirm_discard(self) -> bool:
        self.finish_edit()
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

    # ---------- tab dokumen ----------
    def save_view_state(self):
        state = self.docs[self.cur]
        state.page, state.zoom = self.page, self.zoom

    def load_doc(self):
        state = self.docs[self.cur]
        self.pdf, self.page, self.zoom = state.pdf, state.page, state.zoom
        self.hits = []
        self.crop_scope = None
        self.refresh()

    def add_doc(self, pdf: PdfDoc):
        self.finish_edit()
        self.save_view_state()
        self.docs.append(DocState(pdf))
        self.tab_bar.blockSignals(True)
        index = self.tab_bar.addTab("")
        self.tab_bar.setCurrentIndex(index)
        self.tab_bar.blockSignals(False)
        self.cur = index
        self.load_doc()

    def on_tab_changed(self, index: int):
        if index < 0 or index == self.cur or index >= len(self.docs):
            return
        self.finish_edit()
        self.save_view_state()
        self.cur = index
        self.load_doc()

    def on_tab_moved(self, source: int, target: int):
        self.docs.insert(target, self.docs.pop(source))
        self.cur = self.tab_bar.currentIndex()

    def step_tab(self, step: int):
        self.tab_bar.setCurrentIndex((self.cur + step) % len(self.docs))

    def close_tab(self, index: int):
        if not 0 <= index < len(self.docs):
            return
        if index == self.cur:
            self.finish_edit()
        state = self.docs[index]
        if state.pdf.dirty and len(state.pdf):
            self.tab_bar.setCurrentIndex(index)
            if not self.confirm_discard():
                return
        was_current = index == self.cur
        if len(self.docs) == 1:
            self.docs[0] = DocState(PdfDoc())
            self.load_doc()
            return
        del self.docs[index]
        self.tab_bar.blockSignals(True)
        self.tab_bar.removeTab(index)
        self.tab_bar.blockSignals(False)
        self.cur = self.tab_bar.currentIndex()
        if was_current:
            self.load_doc()

    def open_path(self, path: str):
        """Buka berkas di tab baru (atau pindah ke tabnya bila sudah terbuka)."""
        key = os.path.normcase(os.path.abspath(path))
        for i, state in enumerate(self.docs):
            if state.pdf.path and os.path.normcase(os.path.abspath(state.pdf.path)) == key:
                self.tab_bar.setCurrentIndex(i)
                return
        pdf = PdfDoc()
        try:
            try:
                pdf.open(path)
            except PermissionError as exc:
                if str(exc) != "password":
                    raise
                password = self.ask_password(path)
                if password is None:
                    return
                try:
                    pdf.open(path, password)
                except PermissionError:
                    raise ValueError("Password salah")
        except Exception as exc:
            self.error(str(exc) or type(exc).__name__)
            return
        if not len(self.pdf) and not self.pdf.dirty:  # tab kosong dipakai ulang
            self.finish_edit()
            self.docs[self.cur] = DocState(pdf)
            self.load_doc()
        else:
            self.add_doc(pdf)
        self.warn_risky()

    def warn_risky(self):
        found = risky_content(self.pdf.doc)
        if not found:
            return
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "retroPDF",
            f"Dokumen ini berisi {', '.join(found)}.\n\n"
            "Bersihkan bila berkas berasal dari orang yang tidak Anda percaya, lalu simpan.\n"
            "Ini bukan pemindaian virus.",
            parent=self,
        )
        clean = box.addButton("Bersihkan", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Biarkan", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is clean and self.guard(self.pdf.sanitize):
            left = risky_content(self.pdf.doc)
            if left:
                self.error(f"Masih tersisa: {', '.join(left)}")
            else:
                self.statusBar().showMessage("Sudah dibersihkan. Berlaku setelah disimpan", 8000)

    def open_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Buka", "", ANY_FILTER)
        for path in paths:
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
        self.finish_edit()  # sebelum status "belum disimpan" dicatat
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

    def export_excel(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Ekspor ke Excel", "", "Excel (*.xlsx)")
        if path and self.guard(lambda: self.pdf.export_excel(path)):
            self.statusBar().showMessage("Ekspor Excel selesai", 8000)

    def extract_images(self):
        if not self.need_doc():
            return
        folder = QFileDialog.getExistingDirectory(self, "Folder tujuan")
        files = []
        if folder and self.guard(lambda: files.extend(self.pdf.extract_images(folder, self.stem()))):
            self.statusBar().showMessage(f"{len(files)} gambar disimpan", 8000)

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

    def print_doc(self, pages: list[int] | None = None):
        if not self.need_doc():
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, self)
        if pages is None:
            dialog.setMinMax(1, len(self.pdf))
        if not dialog.exec():
            return
        if pages is None:
            first, last = printer.fromPage() or 1, printer.toPage() or len(self.pdf)
            order = list(range(first - 1, last))
        else:
            order = sorted(pages)

        def run():
            painter = QPainter(printer)
            try:
                for n, i in enumerate(order):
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

    def merge(self, operation):
        """Jalankan operation(password_for) yang memasukkan berkas lain, lalu beri peringatan."""
        locked = []

        def ask(path):
            locked.append(Path(path).name)
            return self.ask_password(path)

        if self.guard(lambda: operation(ask)):
            self.warn_unlocked(locked)
            self.warn_risky()

    def warn_unlocked(self, sources: list[str]):
        """Isi dari berkas terkunci masuk ke dokumen tanpa password: beri tahu sebelum disimpan."""
        if not sources or self.pdf.password:
            return
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "retroPDF",
            f"{', '.join(sources)} dilindungi password, tetapi dokumen ini tidak.\n\n"
            "Bila disimpan, halaman tersebut bisa dibuka tanpa password.",
            parent=self,
        )
        lock = box.addButton("Atur Password", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Biarkan", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is lock:
            self.password()

    def add_files(self, paths: list[str], at: int | None = None):
        self.merge(lambda ask: self.pdf.append(paths, at, ask))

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

    def delete(self, pages: list[int] | None = None):
        if pages is None and self.view.selected is not None:
            self.delete_object(self.view.selected)  # Del pada gambar terpilih
            return
        if self.need_doc():
            pages = pages or self.selected()
            self.guard(lambda: self.pdf.delete(pages))

    def rotate(self, angle: int, pages: list[int] | None = None):
        if self.need_doc():
            pages = pages or self.selected()
            self.guard(lambda: self.pdf.rotate(pages, angle))

    def extract(self, pages: list[int] | None = None):
        if not self.need_doc():
            return
        default = ",".join(str(i + 1) for i in (pages or self.selected()))
        spec, ok = QInputDialog.getText(
            self, "Ekstrak", "Halaman (mis. 1-3,5):", QLineEdit.EchoMode.Normal, default
        )
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Simpan hasil ekstrak", "", PDF_FILTER)
        if path:
            self.guard(lambda: self.pdf.extract(parse_ranges(spec, len(self.pdf)), path))

    def replace_page(self):
        if not self.need_doc():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Pilih pengganti halaman ini", "", ANY_FILTER)
        if path:
            self.merge(lambda ask: self.pdf.replace_page(self.page, path, ask))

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

    def page_numbers(self):
        if self.need_doc():
            self.guard(lambda: self.pdf.stamp("{n} / {total}"))

    def header_footer(self):
        if not self.need_doc():
            return
        places = {
            "Atas tengah": "tc", "Atas kiri": "tl", "Atas kanan": "tr",
            "Bawah tengah": "bc", "Bawah kiri": "bl", "Bawah kanan": "br",
        }
        place, ok = QInputDialog.getItem(self, "Header & Footer", "Letak:", list(places), 0, False)
        if not ok:
            return
        text, ok = QInputDialog.getText(self, "Header & Footer", "Teks ({n} = nomor, {total} = jumlah):")
        if ok and text:
            self.guard(lambda: self.pdf.stamp(text, places[place]))

    def bates(self):
        if not self.need_doc():
            return
        prefix, ok = QInputDialog.getText(self, "Bates Number", "Awalan (boleh kosong):")
        if not ok:
            return
        start, ok = QInputDialog.getInt(self, "Bates Number", "Mulai dari nomor:", 1, 0, 99999999)
        if ok:
            template = prefix + "{n}"
            self.guard(lambda: self.pdf.stamp(template, "br", start=start, digits=6))

    def password(self):
        if not self.need_doc():
            return
        text, ok = QInputDialog.getText(
            self, "Password", "Password baru (kosongkan untuk menghapus):", QLineEdit.EchoMode.Password
        )
        if ok:
            self.guard(lambda: self.pdf.set_password(text))
            self.statusBar().showMessage("Berlaku setelah disimpan", 8000)

    def ocr(self, pages: list[int] | None = None):
        if not self.need_doc():
            return
        def progress(i, total):
            self.statusBar().showMessage(f"OCR halaman {i + 1} dari {total}...")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

        done = []
        if self.guard(lambda: done.append(self.pdf.ocr(progress, pages))):
            self.statusBar().showMessage(f"OCR selesai: {done[0]} halaman dikenali", 8000)

    # ---------- menu klik kanan ----------
    def copy_pages(self, pages: list[int]):
        self.page_clip = self.pdf.copy_pages(pages)
        self.clip_locked = bool(self.pdf.password)
        self.statusBar().showMessage(f"{len(pages)} halaman disalin. Tempel lewat klik kanan.", 6000)

    def paste_pages(self, at: int):
        if self.page_clip is None:
            return
        self.page = at
        if self.guard(lambda: self.pdf.paste_pages(self.page_clip, at)) and self.clip_locked:
            self.warn_unlocked(["Halaman yang disalin"])

    def duplicate_pages(self, pages: list[int]):
        data = self.pdf.copy_pages(pages)
        self.page = pages[-1] + 1
        self.guard(lambda: self.pdf.paste_pages(data, pages[-1] + 1))

    def set_size(self, pages: list[int], size: tuple):
        if self.pdf.has_markup(pages):
            answer = QMessageBox.question(
                self,
                "Set Page Size",
                "Catatan, stabilo, dan kolom formulir pada halaman ini akan hilang saat ukuran diubah. Lanjutkan?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.guard(lambda: self.pdf.set_page_size(pages, *size))

    def crop_pages(self, pages: list[int]):
        self.set_tool("crop")
        self.crop_scope = pages
        self.statusBar().showMessage(f"Seret area yang ingin dipertahankan; berlaku untuk {len(pages)} halaman", 10000)

    def redact_pages(self, pages: list[int]):
        answer = QMessageBox.question(
            self, "Redact", f"Hapus permanen seluruh isi {len(pages)} halaman terpilih? Isinya diganti hitam."
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.guard(lambda: self.pdf.redact_pages(pages))

    def set_thumb_width(self, width: int):
        self.thumb_width = width
        self.thumbs.setIconSize(QSize(width, width * 4 // 3))
        total = sum(self.split.sizes())
        self.split.setSizes([width + 60, max(total - width - 60, 200)])
        self.refresh()

    def page_menu(self, pages: list[int], from_view: bool = False) -> QMenu:
        pages = sorted(set(pages))
        last = pages[-1]
        menu = QMenu(self)

        def add(parent, text, slot, enabled=True):
            action = parent.addAction(text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda _=False, run=slot: run())
            return action

        if from_view:
            add(menu, "Zoom In", lambda: self.set_zoom(self.zoom * 1.2))
            add(menu, "Zoom Out", lambda: self.set_zoom(self.zoom / 1.2))
            add(menu, "Fit Width", self.fit_width)
            menu.addSeparator()
        add(menu, "Copy", lambda: self.copy_pages(pages))
        add(menu, "Paste", lambda: self.paste_pages(last + 1), self.page_clip is not None)
        menu.addSeparator()
        add(menu, "Insert Blank Page", lambda: (setattr(self, "page", last + 1), self.guard(lambda: self.pdf.insert_blank(last + 1))))
        add(menu, "Duplicate", lambda: self.duplicate_pages(pages))
        sizes = menu.addMenu("Set Page Size")
        for name, size in PAGE_SIZES.items():
            add(sizes, name, lambda size=size: self.set_size(pages, size))
        menu.addSeparator()
        add(menu, "Print Pages...", lambda: self.print_doc(pages))
        menu.addSeparator()
        add(menu, "Crop Pages...", lambda: self.crop_pages(pages))
        add(menu, "Delete Pages...", lambda: self.delete(pages))
        add(menu, "Extract Pages...", lambda: self.extract(pages))
        add(menu, "OCR Pages...", lambda: self.ocr(pages))
        turn = menu.addMenu("Rotate Pages")
        add(turn, "Kanan 90\u00b0", lambda: self.rotate(90, pages))
        add(turn, "Kiri 90\u00b0", lambda: self.rotate(-90, pages))
        add(turn, "180\u00b0", lambda: self.rotate(180, pages))
        menu.addSeparator()
        add(menu, "Redact Page(s)", lambda: self.redact_pages(pages))
        menu.addSeparator()
        thumbs = menu.addMenu("Thumbnails")
        for name, width in (("Kecil", 80), ("Sedang", 120), ("Besar", 180)):
            add(thumbs, name, lambda width=width: self.set_thumb_width(width)).setCheckable(True)
            thumbs.actions()[-1].setChecked(self.thumb_width == width)
        return menu

    def thumb_menu(self, pos):
        if not len(self.pdf):
            return
        item = self.thumbs.itemAt(pos)
        if item is not None and not item.isSelected():
            self.thumbs.clearSelection()
            self.thumbs.setCurrentItem(item)
            item.setSelected(True)
        self.page_menu(self.selected()).exec(self.thumbs.viewport().mapToGlobal(pos))

    def view_menu(self, pos):
        if not len(self.pdf):
            return
        self.finish_edit()
        z = self.view.zoom
        xref = self.view.object_at(pymupdf.Point(pos.x() / z, pos.y() / z))
        if xref is not None:
            self.select_object(xref)
            menu = QMenu(self)
            menu.addAction("Delete Image").triggered.connect(lambda _=False: self.delete_object(xref))
        else:
            menu = self.page_menu([self.page], from_view=True)
        menu.exec(self.view.mapToGlobal(pos))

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
        for path in paths:
            self.open_path(path)

    def closeEvent(self, event):
        self.finish_edit()
        for i, state in enumerate(self.docs):
            if state.pdf.dirty and len(state.pdf):
                self.tab_bar.setCurrentIndex(i)
                if not self.confirm_discard():
                    event.ignore()
                    return
        event.accept()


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
    pdf.export_excel(os.path.join(folder, "uji.xlsx"))
    scan = PdfDoc()
    scan.insert_blank(0)
    image = os.path.join(folder, "uji.png")
    pdf.doc[0].get_pixmap(dpi=200).save(image)
    scan.add_image(0, tuple(scan.doc[0].rect), image)
    if not any("berhasil" in text for text, _ in scan.ocr_lines(0)):
        raise RuntimeError("OCR tidak mengenali teks uji")
    window = MainWindow()
    window.pdf = pdf
    window.refresh()
    return 0


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "logo.ico")))
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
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
