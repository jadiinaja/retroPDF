"""Pita menu (ribbon) dan ikon retroPDF."""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

INK = "#33475b"
ACCENT = "#0f8b8d"
HEADER = "#1f3044"

STYLE = f"""
#header {{ background: {HEADER}; }}
#header QTabBar {{ background: transparent; }}
#header QTabBar::tab {{ color: #dfe7ee; padding: 8px 16px; border: none; background: transparent; }}
#header QTabBar::tab:hover {{ background: #2d4460; }}
#header QTabBar::tab:selected {{ color: {HEADER}; background: #f1f5f7; }}
#header QToolButton {{ color: white; border: none; padding: 6px 8px; }}
#header QToolButton:hover {{ background: #2d4460; }}
#header QToolButton:disabled {{ color: #7d8fa1; }}
#header QToolButton#file {{ background: {ACCENT}; padding: 8px 20px; }}
#header QToolButton#file::menu-indicator {{ image: none; }}
#body {{ background: #f1f5f7; border-bottom: 1px solid #c5d0d9; }}
#body QToolButton {{ color: #22313f; border: 1px solid transparent; border-radius: 4px; padding: 3px 6px; }}
#body QToolButton:hover {{ background: #dcebec; }}
#body QToolButton:checked {{ background: #bfe0e0; border-color: {ACCENT}; }}
#caption {{ color: #6b7c8c; font-size: 11px; }}
"""

# nama -> karakter pada font ikon Windows (Segoe MDL2 Assets / Fluent Icons)
GLYPHS = {
    "open": "\ue8e5", "save": "\ue74e", "print": "\ue749", "undo": "\ue7a7", "redo": "\ue7a6",
    "hand": "\ue7c9", "edit": "\ue70f", "zoom_in": "\ue8a3", "zoom_out": "\ue71f", "text": "\ue8d2",
    "sign": "\ue76d", "image": "\ueb9f", "combine": "\ue8c8", "highlight": "\ue7e6",
    "underline": "\ue8dc", "note": "\ue90a", "insert": "\ue710", "rotate": "\ue7ad",
    "delete": "\ue74d", "crop": "\ue7a8", "extract": "\uede1", "replace": "\ue8ab", "split": "\ue8c6",
    "find": "\ue721", "link": "\ue71b", "lock": "\ue72e", "form": "\ue73a", "scan": "\ue8fe",
    "compress": "\ue73f", "info": "\ue946", "watermark": "\ueb42",
}
# nama -> (huruf, warna) untuk ikon berbentuk lembar berhuruf
BADGES = {
    "word": ("W", "#2f6db5"), "excel": ("X", "#2b8a57"), "powerpoint": ("P", "#c8602f"),
    "plain": ("T", INK), "strikeout": ("S", INK), "header": ("H", ACCENT), "number": ("#", ACCENT),
    "bates": ("01", ACCENT), "box": ("□", "#c0392b"), "redact": ("■", "#111111"),
}


def icon(name: str, color: str = INK) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    area = QRectF(0, 0, 64, 64)
    if name in GLYPHS:
        font = QFont()
        font.setFamilies(["Segoe Fluent Icons", "Segoe MDL2 Assets"])
        font.setPixelSize(52)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, GLYPHS[name])
    else:
        letter, tint = BADGES[name]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tint))
        painter.drawRoundedRect(QRectF(8, 4, 48, 56), 8, 8)
        font = QFont("Segoe UI")
        font.setBold(True)
        font.setPixelSize(34 if len(letter) == 1 else 26)
        painter.setFont(font)
        painter.setPen(QColor("white"))
        painter.drawText(QRectF(8, 2, 48, 56), Qt.AlignmentFlag.AlignCenter, letter)
    painter.end()
    return QIcon(pixmap)


def button(entry, big: bool) -> QToolButton:
    """entry: QAction, atau (nama ikon, label, [QAction, ...]) untuk tombol bermenu."""
    b = QToolButton()
    if isinstance(entry, tuple):
        name, label, actions = entry
        menu = QMenu(b)
        menu.addActions(actions)
        b.setMenu(menu)
        b.setIcon(icon(name))
        b.setText(label)
        b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    else:
        b.setDefaultAction(entry)
    if big:
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        b.setIconSize(QSize(30, 30))
        widest = max(b.fontMetrics().horizontalAdvance(t) for t in b.text().split("\n"))
        b.setMinimumWidth(max(62, widest + 26))
    else:
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setIconSize(QSize(16, 16))
    return b


def separator() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.VLine)
    line.setStyleSheet("color: #c5d0d9")
    return line


class Ribbon(QWidget):
    def __init__(self, file_actions, quick_actions, fixed_actions, tabs):
        """tabs: [(judul, [(nama grup, [besar], [kecil])])]."""
        super().__init__()
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QWidget(objectName="header")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(header)
        row.setContentsMargins(0, 0, 8, 0)
        row.setSpacing(0)
        file_button = QToolButton(objectName="file")
        file_button.setText("File")
        file_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(file_button)
        for action in file_actions:
            menu.addSeparator() if action is None else menu.addAction(action)
        file_button.setMenu(menu)
        row.addWidget(file_button)
        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        row.addWidget(self.tabs)
        row.addStretch()
        for action in quick_actions:
            b = QToolButton()
            b.setDefaultAction(action)
            b.setIcon(icon(action.data(), "#ffffff"))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            row.addWidget(b)
        outer.addWidget(header)

        body = QWidget(objectName="body")
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        body.setFixedHeight(104)
        row = QHBoxLayout(body)
        row.setContentsMargins(6, 4, 6, 2)
        fixed = QVBoxLayout()
        fixed.setSpacing(0)
        for entry in fixed_actions:
            fixed.addWidget(button(entry, False))
        fixed.addStretch()
        row.addLayout(fixed)
        row.addWidget(separator())
        self.pages = QStackedWidget()
        row.addWidget(self.pages, 1)
        outer.addWidget(body)

        for title, groups in tabs:
            self.tabs.addTab(title)
            page = QWidget()
            line = QHBoxLayout(page)
            line.setContentsMargins(0, 0, 0, 0)
            for name, big, small in groups:
                line.addLayout(self.group(name, big, small))
                line.addWidget(separator())
            line.addStretch()
            self.pages.addWidget(page)
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex)

    @staticmethod
    def group(name, big, small):
        box = QVBoxLayout()
        box.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(2)
        for entry in big:
            row.addWidget(button(entry, True), alignment=Qt.AlignmentFlag.AlignTop)
        if small:
            grid = QGridLayout()
            grid.setSpacing(0)
            for i, entry in enumerate(small):
                grid.addWidget(button(entry, False), i % 3, i // 3)
            grid.setRowStretch(3, 1)
            row.addLayout(grid)
        box.addLayout(row, 1)
        caption = QLabel(name, objectName="caption")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(caption)
        return box
