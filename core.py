"""Operasi PDF untuk retroPDF (tanpa ketergantungan pada antarmuka)."""

import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pymupdf

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff"}
MAX_UNDO = 30
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

# keluarga font Windows: (biasa, tebal, miring, tebal-miring)
FAMILIES = {
    "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "cambria": ("cambria.ttc", "cambriab.ttf", "cambriai.ttf", "cambriaz.ttf"),
    "times": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "courier": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
    "georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    "segoe": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
}


@dataclass
class TextRun:
    """Potongan teks satu baris dengan gaya yang sama."""

    page: int
    text: str
    bbox: tuple
    origin: tuple
    font: str
    size: float
    color: int
    flags: int


def system_font(name: str, flags: int) -> Path:
    low = name.lower()
    bold = bool(flags & 16) or "bold" in low
    italic = bool(flags & 2) or "italic" in low or "oblique" in low
    family = next((v for k, v in FAMILIES.items() if k in low), None)
    if family is None:
        if flags & 8:
            family = FAMILIES["courier"]
        elif flags & 4:
            family = FAMILIES["times"]
        else:
            family = FAMILIES["arial"]
    return FONT_DIR / family[(1 if bold else 0) + (2 if italic else 0)]


def parse_ranges(spec: str, count: int) -> list[int]:
    """'1-3,5' -> [0, 1, 2, 4]. Nomor halaman mulai dari 1."""
    pages = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        a, sep, b = part.partition("-")
        first = int(a)
        last = int(b) if sep else first
        if not (1 <= first <= count and 1 <= last <= count):
            raise ValueError(f"Halaman di luar rentang 1-{count}: {part}")
        step = 1 if last >= first else -1
        pages.extend(range(first - 1, last - 1 + step, step))
    if not pages:
        raise ValueError("Tidak ada halaman yang dipilih")
    return pages


def open_as_pdf(path: str, password: str | None = None) -> pymupdf.Document:
    """Buka PDF atau gambar sebagai dokumen PDF di memori."""
    data = Path(path).read_bytes()
    if Path(path).suffix.lower() in IMAGE_EXT:
        with pymupdf.open(stream=data, filetype=Path(path).suffix[1:]) as img:
            return pymupdf.open(stream=img.convert_to_pdf(), filetype="pdf")
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass and not (password and doc.authenticate(password)):
        doc.close()
        raise PermissionError("password")
    return doc


class PdfDoc:
    def __init__(self):
        self.doc = pymupdf.open()
        self.path: str | None = None
        self.password: str | None = None
        self.dirty = False
        self._undo: list[bytes] = []
        self._redo: list[bytes] = []

    def __len__(self):
        return len(self.doc)

    # ---------- berkas ----------
    def open(self, path: str, password: str | None = None):
        doc = open_as_pdf(path, password)
        encrypted = bool(password) and bool(doc.metadata.get("encryption"))
        if encrypted:
            doc = pymupdf.open(
                stream=doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE), filetype="pdf"
            )
        self.doc = doc
        is_pdf = Path(path).suffix.lower() == ".pdf"
        self.path = path if is_pdf else None
        self.password = password if encrypted else None
        self.dirty = not is_pdf
        self._undo.clear()
        self._redo.clear()

    def save(self, path: str, compress: bool = False):
        if not len(self.doc):
            raise ValueError("Dokumen kosong")
        options = {"garbage": 4 if compress else 1, "deflate": True}
        if compress:
            options.update(deflate_images=True, deflate_fonts=True, use_objstms=True)
        if self.password:
            options.update(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw=self.password,
                owner_pw=self.password,
            )
        folder = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=folder)
        os.close(fd)
        try:
            self.doc.save(tmp, **options)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self.path = path
        self.dirty = False

    # ---------- undo ----------
    def _snapshot(self) -> bytes:
        return self.doc.tobytes() if len(self.doc) else b""

    def _restore(self, data: bytes):
        self.doc = pymupdf.open(stream=data, filetype="pdf") if data else pymupdf.open()

    def change(self, func):
        """Jalankan perubahan; kembalikan keadaan semula jika gagal."""
        before = self._snapshot()
        try:
            result = func()
        except Exception:
            self._restore(before)
            raise
        self._undo.append(before)
        del self._undo[:-MAX_UNDO]
        self._redo.clear()
        self.dirty = True
        return result

    def undo(self):
        if self._undo:
            self._redo.append(self._snapshot())
            self._restore(self._undo.pop())
            self.dirty = True

    def redo(self):
        if self._redo:
            self._undo.append(self._snapshot())
            self._restore(self._redo.pop())
            self.dirty = True

    # ---------- halaman ----------
    def append(self, paths: list[str], at: int | None = None, password_for=None):
        def run():
            pos = len(self.doc) if at is None else at
            for path in paths:
                try:
                    src = open_as_pdf(path)
                except PermissionError:
                    src = open_as_pdf(path, password_for(path) if password_for else None)
                with src:
                    self.doc.insert_pdf(src, start_at=pos)
                    pos += len(src)

        self.change(run)

    def insert_blank(self, at: int):
        def run():
            ref = self.doc[min(at, len(self.doc) - 1)].rect if len(self.doc) else pymupdf.paper_rect("a4")
            self.doc.new_page(pno=at if at < len(self.doc) else -1, width=ref.width, height=ref.height)

        self.change(run)

    def delete(self, pages: list[int]):
        if len(set(pages)) >= len(self.doc):
            raise ValueError("Dokumen harus menyisakan minimal satu halaman")
        self.change(lambda: self.doc.delete_pages(sorted(set(pages))))

    def rotate(self, pages: list[int], angle: int):
        def run():
            for i in pages:
                self.doc[i].set_rotation((self.doc[i].rotation + angle) % 360)

        self.change(run)

    def reorder(self, order: list[int]):
        if sorted(order) != list(range(len(self.doc))):
            raise ValueError("Urutan halaman tidak lengkap")
        self.change(lambda: self.doc.select(order))

    def extract(self, pages: list[int], path: str):
        with pymupdf.open() as out:
            for i in pages:
                out.insert_pdf(self.doc, from_page=i, to_page=i)
            out.save(path, garbage=3, deflate=True)

    def split(self, folder: str, every: int, stem: str) -> list[str]:
        files = []
        for n, start in enumerate(range(0, len(self.doc), every), 1):
            target = os.path.join(folder, f"{stem}_{n:03d}.pdf")
            if os.path.exists(target):
                raise FileExistsError(f"Berkas sudah ada: {target}")
            self.extract(list(range(start, min(start + every, len(self.doc)))), target)
            files.append(target)
        return files

    # ---------- edit isi ----------
    # Koordinat "view" mengikuti halaman yang tampil (sudah diputar);
    # PyMuPDF bekerja pada koordinat halaman sebelum diputar.
    def to_page(self, page_no: int, shape):
        return shape * self.doc[page_no].derotation_matrix

    def text_run_at(self, page_no: int, point) -> TextRun | None:
        p = self.to_page(page_no, pymupdf.Point(point))
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        for block in self.doc[page_no].get_text("dict", flags=flags)["blocks"]:
            for line in block.get("lines", []):
                if abs(line["dir"][0] - 1) > 0.01:
                    continue
                runs = []
                for span in line["spans"]:
                    key = (span["font"], round(span["size"], 1), span["color"])
                    if runs and runs[-1][0] == key:
                        runs[-1][1].append(span)
                    else:
                        runs.append((key, [span]))
                for _, spans in runs:
                    box = pymupdf.Rect(spans[0]["bbox"])
                    for span in spans[1:]:
                        box |= pymupdf.Rect(span["bbox"])
                    if box.contains(p):
                        s = spans[0]
                        return TextRun(
                            page_no,
                            "".join(x["text"] for x in spans).replace("\xa0", " "),
                            tuple(box),
                            tuple(s["origin"]),
                            s["font"],
                            s["size"],
                            s["color"],
                            s["flags"],
                        )
        return None

    def _font_for(self, run: TextRun, text: str) -> pymupdf.Font:
        """Pakai font asli bila memuat semua huruf; jika tidak, font Windows."""
        page = self.doc[run.page]
        for item in page.get_fonts(full=True):
            xref, base = item[0], item[3]
            if base.split("+")[-1] != run.font.split("+")[-1]:
                continue
            buffer = self.doc.extract_font(xref)[3]
            if not buffer:
                continue
            try:
                font = pymupdf.Font(fontbuffer=buffer)
            except Exception:
                continue
            if all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
                return font
        path = system_font(run.font, run.flags)
        return pymupdf.Font(fontfile=str(path)) if path.exists() else pymupdf.Font("helv")

    def replace_text(self, run: TextRun, new_text: str):
        def run_change():
            font = self._font_for(run, new_text)
            page = self.doc[run.page]
            box = pymupdf.Rect(run.bbox)
            # dipersempit agar baris di atas/bawah tidak ikut terhapus
            trim = box.height * 0.2
            page.add_redact_annot(
                pymupdf.Rect(box.x0 + 0.2, box.y0 + trim, box.x1 - 0.2, box.y1 - trim),
                fill=False,
            )
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            )
            if not new_text:
                return
            page = self.doc[run.page]
            size = run.size
            limit = page.cropbox.width - run.origin[0] - 4
            width = font.text_length(new_text, fontsize=size)
            if width > limit > 0:
                size *= limit / width
            color = tuple(c / 255 for c in pymupdf.sRGB_to_rgb(run.color))
            writer = pymupdf.TextWriter(page.rect, color=color)
            writer.append(run.origin, new_text, font=font, fontsize=size)
            rotation = page.rotation
            page.set_rotation(0)
            writer.write_text(page)
            page.set_rotation(rotation)

        self.change(run_change)

    def add_text(self, page_no: int, point, text: str, size: float, color=(0, 0, 0)):
        def run():
            page = self.doc[page_no]
            path = FONT_DIR / "arial.ttf"
            name = "arial" if path.exists() else "helv"
            first = pymupdf.Point(point)
            for n, line in enumerate(text.split("\n")):
                pos = (first + (0, size + n * size * 1.2)) * page.derotation_matrix
                page.insert_text(
                    pos,
                    line,
                    fontsize=size,
                    fontname=name,
                    fontfile=str(path) if path.exists() else None,
                    color=color,
                    rotate=page.rotation,
                )

        self.change(run)

    def markup(self, page_no: int, rect, kind: str) -> bool:
        """kind: highlight, underline, strikeout. False bila tak ada teks."""
        page = self.doc[page_no]
        area = self.to_page(page_no, pymupdf.Rect(rect))
        hits = [pymupdf.Rect(w[:4]) for w in page.get_text("words") if area.intersects(w[:4])]
        if not hits:
            return False

        def run():
            p = self.doc[page_no]
            add = {
                "highlight": p.add_highlight_annot,
                "underline": p.add_underline_annot,
                "strikeout": p.add_strikeout_annot,
            }[kind]
            add(hits).update()

        self.change(run)
        return True

    def add_note(self, page_no: int, point, text: str):
        def run():
            page = self.doc[page_no]
            page.add_text_annot(pymupdf.Point(point) * page.derotation_matrix, text)

        self.change(run)

    def add_box(self, page_no: int, rect):
        def run():
            page = self.doc[page_no]
            annot = page.add_rect_annot(pymupdf.Rect(rect) * page.derotation_matrix)
            annot.set_colors(stroke=(0.85, 0.1, 0.1))
            annot.set_border(width=1.5)
            annot.update()

        self.change(run)

    def redact(self, page_no: int, rect):
        """Hapus permanen isi di dalam kotak lalu tutup hitam."""

        def run():
            page = self.doc[page_no]
            page.add_redact_annot(pymupdf.Rect(rect) * page.derotation_matrix, fill=(0, 0, 0))
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
            )

        self.change(run)

    def add_image(self, page_no: int, rect, path: str):
        def run():
            page = self.doc[page_no]
            page.insert_image(
                pymupdf.Rect(rect) * page.derotation_matrix,
                filename=path,
                rotate=page.rotation,
            )

        self.change(run)

    # ---------- formulir ----------
    def widget_at(self, page_no: int, point):
        p = self.to_page(page_no, pymupdf.Point(point))
        for w in self.doc[page_no].widgets():
            if w.rect.contains(p):
                return {
                    "xref": w.xref,
                    "type": w.field_type,
                    "value": w.field_value,
                    "name": w.field_name,
                    "choices": w.choice_values,
                }
        return None

    def set_widget(self, page_no: int, xref: int, value):
        def run():
            page = self.doc[page_no]
            for w in page.widgets():
                if w.xref == xref:
                    w.field_value = value
                    w.update()
                    return

        self.change(run)

    # ---------- seluruh dokumen ----------
    def watermark(self, text: str, opacity: float = 0.2):
        def run():
            font = pymupdf.Font("hebo")
            for page in self.doc:
                rotation = page.rotation
                page.set_rotation(0)
                r = page.rect
                size = min(r.width, r.height) * 0.9 / max(font.text_length(text, 1), 1)
                center = pymupdf.Point(r.width / 2, r.height / 2)
                writer = pymupdf.TextWriter(r, color=(0.5, 0.5, 0.5), opacity=opacity)
                start = center - (font.text_length(text, size) / 2, -size / 3)
                writer.append(start, text, font=font, fontsize=size)
                writer.write_text(page, morph=(center, pymupdf.Matrix(45 + rotation)))
                page.set_rotation(rotation)

        self.change(run)

    def page_numbers(self, template: str = "{n} / {total}", size: float = 10):
        def run():
            for i, page in enumerate(self.doc):
                label = template.replace("{n}", str(i + 1)).replace("{total}", str(len(self.doc)))
                width = pymupdf.get_text_length(label, "helv", size)
                pos = pymupdf.Point((page.rect.width - width) / 2, page.rect.height - 24)
                page.insert_text(
                    pos * page.derotation_matrix, label, fontsize=size, rotate=page.rotation
                )

        self.change(run)

    def set_password(self, password: str | None):
        self.password = password or None
        self.dirty = True

    def export_text(self, path: str):
        Path(path).write_text("\f".join(p.get_text() for p in self.doc).replace("\xa0", " "), encoding="utf-8")

    def export_images(self, folder: str, stem: str, dpi: int = 150) -> list[str]:
        files = []
        for i, page in enumerate(self.doc):
            target = os.path.join(folder, f"{stem}_{i + 1:03d}.png")
            if os.path.exists(target):
                raise FileExistsError(f"Berkas sudah ada: {target}")
            page.get_pixmap(dpi=dpi).save(target)
            files.append(target)
        return files

    def export_pptx(self, path: str, dpi: int = 150):
        """Satu halaman menjadi satu slide berisi gambar halaman."""
        from pptx import Presentation

        emu = 12700  # EMU per poin PDF
        low, high = 914400, 51206400  # batas ukuran slide PowerPoint
        first = self.doc[0].rect
        width, height = first.width * emu, first.height * emu
        fit = min(1, high / max(width, height))
        deck = Presentation()
        deck.slide_width = max(low, int(width * fit))
        deck.slide_height = max(low, int(height * fit))
        for page in self.doc:
            slide = deck.slides.add_slide(deck.slide_layouts[6])  # kosong
            scale = min(deck.slide_width / page.rect.width, deck.slide_height / page.rect.height)
            w, h = int(page.rect.width * scale), int(page.rect.height * scale)
            image = io.BytesIO(page.get_pixmap(dpi=dpi).tobytes("png"))
            slide.shapes.add_picture(
                image, (deck.slide_width - w) // 2, (deck.slide_height - h) // 2, w, h
            )
        deck.save(path)

    def export_word(self, path: str):
        from pdf2docx import Converter

        conv = Converter(stream=self.doc.tobytes())
        try:
            conv.convert(path)
        finally:
            conv.close()

    def ocr(self, tessdata: str, language: str = "ind+eng", progress=None):
        """Tambah lapisan teks tak terlihat pada halaman hasil scan."""

        def run():
            for i in range(len(self.doc)):
                if progress:
                    progress(i, len(self.doc))
                page = self.doc[i]
                if page.get_text().strip():
                    continue
                rotation = page.rotation
                page.set_rotation(0)
                pix = page.get_pixmap(dpi=300)
                data = pix.pdfocr_tobytes(language=language, tessdata=tessdata)
                with pymupdf.open(stream=io.BytesIO(data), filetype="pdf") as layer:
                    # ganti halaman dengan versi yang berisi gambar + teks OCR
                    rect = page.rect
                    new = self.doc.new_page(pno=i, width=rect.width, height=rect.height)
                    new.show_pdf_page(new.rect, layer, 0)
                    new.set_rotation(rotation)
                self.doc.delete_page(i + 1)

        self.change(run)

    def search(self, needle: str) -> list[tuple]:
        """Daftar (halaman, rect pada koordinat view)."""
        found = []
        for i, page in enumerate(self.doc):
            for r in page.search_for(needle):
                found.append((i, r * page.rotation_matrix))
        return found
