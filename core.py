"""Operasi PDF untuk retroPDF (tanpa ketergantungan pada antarmuka)."""

import asyncio
import io
import math
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image, ImageOps

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff"}
MAX_UNDO = 30
MAX_UNDO_BYTES = 500_000_000  # tiap langkah menyimpan seluruh dokumen
ACTION = re.compile(r"/S\s*/(JavaScript|Launch)\b")  # aksi PDF yang bisa menjalankan sesuatu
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

FONT_CHOICES = [
    "Arial", "Times New Roman", "Calibri", "Cambria", "Tahoma",
    "Verdana", "Georgia", "Segoe UI", "Courier New",
]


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
    angle: float = 0  # arah tulisan pada halaman sebelum diputar


@dataclass
class ScanArea:
    """Hasil analisis piksel di area teks pada halaman scan (koordinat view)."""

    ink: tuple  # kotak tinta: x0, y0, x1, y1
    baseline: float
    size: float
    color: tuple
    background: tuple


def _key(name: str) -> str:
    return "".join(c for c in name.split("+")[-1].lower() if c.isalnum())


@lru_cache(maxsize=1)
def installed_fonts() -> dict:
    """Nama PostScript/lengkap -> (berkas, nomor) untuk semua font terpasang."""
    found = {}
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"
    for folder in (FONT_DIR, local):
        for path in folder.glob("*.[ot]t[fc]"):
            try:
                with open(path, "rb") as file:
                    if path.suffix.lower() == ".ttc":
                        faces = TTCollection(file, lazy=True).fonts
                    else:
                        faces = [TTFont(file, lazy=True)]
                    for number, face in enumerate(faces):
                        for name_id in (6, 4):
                            name = face["name"].getDebugName(name_id)
                            if name:
                                found.setdefault(_key(name), (path, number))
            except Exception:
                continue
    return found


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


def plain_family(name: str) -> str:
    low = name.split("+")[-1].lower()
    for word in ("bold", "italic", "oblique"):
        low = low.replace(word, "")
    return low


def run_style(run: TextRun) -> int:
    """Bit tebal (16) dan miring (2) dari sebuah potongan teks."""
    low = run.font.lower()
    bold = run.flags & 16 or "bold" in low
    italic = run.flags & 2 or "italic" in low or "oblique" in low
    return (16 if bold else 0) | (2 if italic else 0)


@lru_cache(maxsize=64)
def load_font(path: Path) -> pymupdf.Font:
    return pymupdf.Font(fontfile=str(path)) if path.exists() else pymupdf.Font("helv")


@lru_cache(maxsize=256)
def _sample(path: Path, text: str):
    """Tulis teks dengan sebuah font (ukuran 40), kembalikan potongan tintanya."""
    font = load_font(path)
    with pymupdf.open() as doc:
        page = doc.new_page(width=font.text_length(text, 40) + 80, height=140)
        writer = pymupdf.TextWriter(page.rect)
        writer.append((40, 80), text, font=font, fontsize=40)
        writer.write_text(page)
        pix = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
    ink = 255 - np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, : pix.width]
    ys, xs = np.nonzero((ink > 100).any(axis=1))[0], np.nonzero((ink > 100).any(axis=0))[0]
    return ink[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1] if len(ys) else None


def windows_ocr(image: np.ndarray) -> list[list[tuple]]:
    """OCR bawaan Windows. Gambar BGRA -> baris berisi (teks, x, y, lebar, tinggi)."""
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    async def recognize():
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("Bahasa OCR belum terpasang di Pengaturan Windows")
        writer = DataWriter()
        writer.write_bytes(image.tobytes())
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.shape[1], image.shape[0]
        )
        result = await engine.recognize_async(bitmap)
        lines = []
        for line in result.lines:
            boxes = [(w.text, w.bounding_rect) for w in line.words]
            lines.append([(t, r.x, r.y, r.width, r.height) for t, r in boxes])
        return lines

    # utas terpisah: utas antarmuka tidak boleh menunggu operasi WinRT
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(recognize())).result()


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


def _open_source(path: str, password_for=None) -> pymupdf.Document:
    """Buka berkas yang akan disisipkan; tanyakan password bila perlu."""
    try:
        return open_as_pdf(path)
    except PermissionError:
        try:
            return open_as_pdf(path, password_for(path) if password_for else None)
        except PermissionError:
            raise ValueError(f"Password salah atau dibatalkan: {Path(path).name}") from None


def _objects(doc):
    for xref in range(1, doc.xref_length()):
        try:
            yield xref, doc.xref_object(xref, compressed=True)
        except Exception:  # objek rusak di berkas orang lain
            continue


def risky_content(doc) -> list[str]:
    """Jenis isi aktif di dalam PDF. Ini bukan pemindai virus."""
    found = set()
    if doc.embfile_count():
        found.add("lampiran berkas")
    for _, source in _objects(doc):
        if re.search(r"/Subtype\s*/FileAttachment\b", source):
            found.add("lampiran berkas")
        for kind in ACTION.findall(source):
            found.add("script (JavaScript)" if kind == "JavaScript" else "perintah menjalankan program")
    return sorted(found)


def _check_free(targets):
    """Periksa semua nama dulu agar tidak berhenti di tengah dengan hasil setengah jadi."""
    for target in targets:
        if os.path.exists(target):
            raise FileExistsError(f"Berkas sudah ada: {target}")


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
        options = {"garbage": 4 if compress else 3, "deflate": True}
        if compress:
            options.update(deflate_images=True, deflate_fonts=True, use_objstms=True)
        options.update(self._encryption())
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

    def _encryption(self) -> dict:
        if not self.password:
            return {}
        return {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": self.password, "owner_pw": self.password}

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
        total = sum(map(len, self._undo))
        while total > MAX_UNDO_BYTES and len(self._undo) > 1:  # satu langkah selalu bisa diurungkan
            total -= len(self._undo.pop(0))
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
            added = []  # bookmark berkas sisipan; insert_pdf tidak ikut membawanya
            for path in paths:
                with _open_source(path, password_for) as src:
                    self.doc.insert_pdf(src, start_at=pos)
                    for level, title, page, dest in src.get_toc(simple=False):
                        added.append([level, title, page + pos if page > 0 else page, dest])
                    pos += len(src)
            if added:
                self.doc.set_toc(self.doc.get_toc(simple=False) + added)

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

    def replace_page(self, page_no: int, path: str, password_for=None):
        """Ganti satu halaman dengan isi berkas lain."""

        def run():
            with _open_source(path, password_for) as src:
                count = len(src)
                self.doc.insert_pdf(src, start_at=page_no)
            self.doc.delete_page(page_no + count)

        self.change(run)

    def crop(self, page_no: int, rect, pages: list[int]):
        """Potong tepi halaman sesuai kotak yang digambar di page_no."""

        def run():
            view = pymupdf.Rect(rect)
            for i in pages:
                page = self.doc[i]
                area = (view & page.rect) * page.derotation_matrix
                origin = page.cropbox.tl
                area = pymupdf.Rect(area.tl + origin, area.br + origin) & page.mediabox
                if area.width < 10 or area.height < 10:
                    raise ValueError("Area potong terlalu kecil")
                page.set_cropbox(area)

        self.change(run)

    def add_link(self, page_no: int, rect, url: str):
        def run():
            page = self.doc[page_no]
            target = url if url.startswith(("http://", "https://", "mailto:")) else "https://" + url
            area = pymupdf.Rect(rect) * page.derotation_matrix
            page.insert_link({"kind": pymupdf.LINK_URI, "from": area, "uri": target})

        self.change(run)

    def copy_pages(self, pages: list[int]) -> bytes:
        """Salinan halaman terpilih sebagai berkas PDF di memori (untuk Copy/Paste)."""
        with pymupdf.open() as out:
            for i in sorted(set(pages)):
                out.insert_pdf(self.doc, from_page=i, to_page=i)
            return out.tobytes()

    def paste_pages(self, data: bytes, at: int):
        def run():
            with pymupdf.open(stream=data, filetype="pdf") as src:
                self.doc.insert_pdf(src, start_at=min(at, len(self.doc)) if len(self.doc) else -1)

        self.change(run)

    def has_markup(self, pages: list[int]) -> bool:
        """Apakah ada anotasi atau kolom formulir (hilang bila halaman dibentuk ulang)."""
        return any(
            next(self.doc[i].annots(), None) is not None or next(self.doc[i].widgets(), None) is not None
            for i in pages
        )

    def redact_pages(self, pages: list[int]):
        """Hapus permanen seluruh isi halaman terpilih (menjadi hitam)."""

        def run():
            for i in sorted(set(pages)):
                page = self.doc[i]
                area = page.rect * page.derotation_matrix
                self._purge_copies(page.get_text(clip=area))
                page = self.doc[i]
                self._drop_objects(page, area)
                page.add_redact_annot(area, fill=(0, 0, 0))
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                )

        self.change(run)

    def set_page_size(self, pages: list[int], width: float, height: float):
        """Ubah ukuran kertas; isi halaman diskalakan pas. Mengikuti arah halaman."""

        def run():
            toc = self.doc.get_toc(simple=False)
            for i in sorted(set(pages)):
                src = self.doc[i]  # ukuran tampilan (sudah memperhitungkan putaran)
                rotation = src.rotation
                landscape = src.rect.width > src.rect.height
                big, small = max(width, height), min(width, height)
                w, h = (big, small) if landscape else (small, big)
                if rotation in (90, 270):
                    w, h = h, w  # halaman baru dibuat tanpa putaran, lalu diputar lagi
                new = self.doc.new_page(pno=i, width=w, height=h)
                with pymupdf.open(stream=self.copy_pages([i + 1]), filetype="pdf") as one:
                    one[0].set_rotation(0)  # show_pdf_page tidak memutar isi halaman sumber
                    view = one[0].rect
                    new.show_pdf_page(new.rect, one, 0)
                    # tautan ikut dipindahkan agar tidak hilang
                    fit = min(w / view.width, h / view.height)
                    shift = pymupdf.Matrix(fit, 0, 0, fit, (w - view.width * fit) / 2, (h - view.height * fit) / 2)
                    for link in one[0].get_links():
                        if link["kind"] == pymupdf.LINK_URI:
                            new.insert_link({**link, "from": pymupdf.Rect(link["from"]) * shift})
                new.set_rotation(rotation)
                self.doc.delete_page(i + 1)
            if toc:  # bookmark ke halaman yang dibentuk ulang tidak lagi menunjuk ke mana pun
                self.doc.set_toc(
                    [e[:3] if e[3].get("kind") == pymupdf.LINK_GOTO else e for e in toc]
                )

        self.change(run)

    def extract(self, pages: list[int], path: str):
        with pymupdf.open() as out:
            for i in pages:
                out.insert_pdf(self.doc, from_page=i, to_page=i)
            out.save(path, garbage=3, deflate=True, **self._encryption())

    def split(self, folder: str, every: int, stem: str) -> list[str]:
        starts = range(0, len(self.doc), every)
        files = [os.path.join(folder, f"{stem}_{n:03d}.pdf") for n in range(1, len(starts) + 1)]
        _check_free(files)
        for start, target in zip(starts, files):
            self.extract(list(range(start, min(start + every, len(self.doc)))), target)
        return files

    # ---------- edit isi ----------
    # Koordinat "view" mengikuti halaman yang tampil (sudah diputar);
    # PyMuPDF bekerja pada koordinat halaman sebelum diputar.
    def to_page(self, page_no: int, shape):
        return shape * self.doc[page_no].derotation_matrix

    def text_runs(self, page_no: int) -> list[TextRun]:
        """Semua teks yang terlihat, dipecah per baris dan per gaya."""
        page = self.doc[page_no]
        hidden = [pymupdf.Rect(t["bbox"]) for t in page.get_texttrace() if t["type"] == 3]
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        found = []
        for block in page.get_text("dict", flags=flags)["blocks"]:
            for line in block.get("lines", []):
                dx, dy = line["dir"]
                if max(abs(dx), abs(dy)) < 0.999:
                    continue  # tulisan miring diagonal
                groups = []
                for span in line["spans"]:
                    key = (span["font"], round(span["size"], 1), span["color"])
                    if groups and groups[-1][0] == key:
                        groups[-1][1].append(span)
                    else:
                        groups.append((key, [span]))
                for _, spans in groups:
                    text = "".join(x["text"] for x in spans).replace("\xa0", " ")
                    if not text.strip():
                        continue
                    box = pymupdf.Rect(spans[0]["bbox"])
                    for span in spans[1:]:
                        box |= pymupdf.Rect(span["bbox"])
                    middle = (box.tl + box.br) / 2
                    if any(h.contains(middle) for h in hidden):
                        continue
                    s = spans[0]
                    found.append(
                        TextRun(
                            page_no, text, tuple(box), tuple(s["origin"]), s["font"], s["size"],
                            s["color"], s["flags"], round(math.degrees(math.atan2(-dy, dx)) / 90) * 90,
                        )
                    )
        return found

    def text_run_at(self, page_no: int, point) -> TextRun | None:
        p = self.to_page(page_no, pymupdf.Point(point))
        return next((r for r in self.text_runs(page_no) if pymupdf.Rect(r.bbox).contains(p)), None)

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
        match = installed_fonts().get(_key(run.font))
        if match and match[0].suffix.lower() != ".ttc":
            font = pymupdf.Font(fontfile=str(match[0]))
            if all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
                return font
        path = system_font(run.font, run.flags)
        return pymupdf.Font(fontfile=str(path)) if path.exists() else pymupdf.Font("helv")

    def replace_text(self, run: TextRun, new_text: str, family=None, style=None, size=None):
        """Ganti teks. Tanpa family/style/size, gaya aslinya dipertahankan."""

        def run_change():
            if family is None and style in (None, run_style(run)):
                font = self._font_for(run, new_text)
            else:
                chosen = run_style(run) if style is None else style
                font = load_font(system_font(family or plain_family(run.font), chosen))
            page = self.doc[run.page]
            rotation = page.rotation
            box = pymupdf.Rect(run.bbox)
            # dipersempit agar baris di atas/bawah tidak ikut terhapus
            if run.angle % 180 == 0:
                trim = box.height * 0.2
                area = box + (0.2, trim, -0.2, -trim)
            else:
                trim = box.width * 0.2
                area = box + (trim, 0.2, -trim, -0.2)
            self._redact_keeping_links(
                run.page, area, False, pymupdf.PDF_REDACT_IMAGE_NONE, pymupdf.PDF_REDACT_LINE_ART_NONE
            )
            if not new_text:
                return
            page = self.doc[run.page]
            page.set_rotation(0)
            x, y = run.origin
            limit = {0: page.rect.width - x, 90: y, 180: x, 270: page.rect.height - y}[run.angle % 360] - 4
            points = size or run.size
            width = font.text_length(new_text, fontsize=points)
            if width > limit > 0:
                points *= limit / width
            color = tuple(c / 255 for c in pymupdf.sRGB_to_rgb(run.color))
            origin = pymupdf.Point(run.origin)
            # ruang tulis dibuat luas: teks baru diputar setelah ditulis mendatar
            writer = pymupdf.TextWriter(page.rect, color=color)
            writer.append(origin, new_text, font=font, fontsize=points)
            writer.write_text(page, morph=(origin, pymupdf.Matrix(run.angle)))
            page.set_rotation(rotation)

        self.change(run_change)

    def _redact_keeping_links(self, page_no: int, area, fill, images, graphics):
        """Hapus isi di dalam area untuk ditulis ulang; tautannya dipasang kembali."""
        page = self.doc[page_no]
        links = page.get_links()
        page.add_redact_annot(area, fill=fill)
        page.apply_redactions(images=images, graphics=graphics)
        page = self.doc[page_no]
        kept = {link["xref"] for link in page.get_links()}
        for link in links:
            if link["xref"] not in kept:
                page.insert_link({k: v for k, v in link.items() if k not in ("xref", "id")})

    # ---------- halaman hasil scan ----------
    def is_scan(self, page_no: int) -> bool:
        page = self.doc[page_no]
        covered = sum(
            abs(pymupdf.Rect(i["bbox"]) * page.rotation_matrix & page.rect)
            for i in page.get_image_info()
        )
        return covered > 0.8 * abs(page.rect)

    def ocr_lines(self, page_no: int) -> list[tuple]:
        """Kenali tulisan pada gambar halaman -> (teks, kotak view)."""
        page = self.doc[page_no]
        zoom = min(200 / 72, 9000 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        found = []
        for words in windows_ocr(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGRA)):
            groups = []
            for word in words:
                last = groups[-1][-1] if groups else None
                # jarak lebar berarti sudah pindah kolom tabel
                if last and word[1] - (last[1] + last[3]) < 2.5 * max(word[4], last[4]):
                    groups[-1].append(word)
                else:
                    groups.append([word])
            for group in groups:
                box = pymupdf.Rect(
                    min(w[1] for w in group), min(w[2] for w in group),
                    max(w[1] + w[3] for w in group), max(w[2] + w[4] for w in group),
                )
                found.append((" ".join(w[0] for w in group), box / zoom))
        return found

    def match_font(self, page_no: int, area: ScanArea, text: str) -> tuple:
        """Bandingkan bentuk tulisan scan dengan font Windows -> (nama, gaya, ukuran)."""
        if not text.strip():
            return "Arial", 0, area.size
        zoom = 300 / 72
        clip = pymupdf.Rect(area.ink)
        pix = self.doc[page_no].get_pixmap(
            matrix=pymupdf.Matrix(zoom, zoom), clip=clip, colorspace=pymupdf.csGRAY, alpha=False
        )
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, : pix.width]
        gray = gray.astype(np.float32)
        ink = np.clip(np.percentile(gray, 85) - gray, 0, None)
        shape = (max(16, min(1600, round(40 * clip.width / clip.height))), 40)

        def normal(image):
            small = cv2.GaussianBlur(cv2.resize(image, shape, interpolation=cv2.INTER_AREA), (0, 0), 1)
            small = small - small.mean()
            return small / (np.linalg.norm(small) or 1)

        target, best = normal(ink), None
        for name in FONT_CHOICES:
            for style in (0, 16, 2, 18):
                sample = _sample(system_font(name, style), text)
                if sample is None:
                    continue
                height, width = sample.shape
                stretch = abs(math.log((width / height) / (clip.width / clip.height)))
                score = float((target * normal(sample.astype(np.float32))).sum()) - stretch
                if best is None or score > best[0]:
                    size = 40 * (clip.width / width if len(text) > 3 else clip.height / height)
                    best = (score, name, style, round(size * 4) / 4)
        return best[1:] if best else ("Arial", 0, area.size)

    def scan_area(self, page_no: int, rect) -> ScanArea | None:
        """Cari tinta di dalam kotak; perkirakan ukuran huruf dan warnanya."""
        zoom = 300 / 72
        page = self.doc[page_no]
        clip = pymupdf.Rect(rect) & page.rect
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(float)
        gray = rgb @ (0.299, 0.587, 0.114)
        paper = np.percentile(gray, 85)
        ink = gray < paper - 60
        # garis tabel (hampir penuh selebar/setinggi kotak) bukan huruf
        ink[ink.mean(axis=1) > 0.85, :] = False
        ink[:, ink.mean(axis=0) > 0.9] = False
        rows, cols = ink.sum(axis=1), ink.sum(axis=0)
        if rows.sum() < 10:
            return None
        ys, xs = np.nonzero(rows)[0], np.nonzero(cols)[0]
        baseline = np.nonzero(rows > rows.max() * 0.35)[0][-1] + 1
        cap = max(baseline - ys[0], 1)
        dark = rgb[ink & (gray <= np.percentile(gray[ink], 50))]
        light = rgb[gray > paper - 15]

        def point(x, y):
            return ((pix.x + x) / zoom, (pix.y + y) / zoom)

        x0, y0 = point(xs[0], ys[0])
        x1, y1 = point(xs[-1] + 1, ys[-1] + 1)
        return ScanArea(
            (x0, y0, x1, y1),
            point(0, baseline)[1],
            round(float(cap / zoom / 0.72) * 2) / 2,
            tuple(float(v) / 255 for v in np.median(dark, axis=0)),
            tuple(float(v) / 255 for v in np.median(light, axis=0)),
        )

    def replace_scan(self, page_no: int, area: ScanArea, text: str, font_name: str, flags: int, size: float):
        """Timpa tulisan pada gambar scan dengan teks baru."""

        def run():
            font = load_font(system_font(font_name, flags))
            page = self.doc[page_no]
            box = pymupdf.Rect(area.ink) + (-0.8, -0.8, 0.8, 0.8)
            self._redact_keeping_links(
                page_no,
                box * page.derotation_matrix,
                area.background,
                pymupdf.PDF_REDACT_IMAGE_PIXELS,
                pymupdf.PDF_REDACT_LINE_ART_NONE,
            )
            if not text:
                return
            page = self.doc[page_no]
            origin = pymupdf.Point(area.ink[0], area.baseline) * page.derotation_matrix
            rotation = page.rotation
            page.set_rotation(0)
            writer = pymupdf.TextWriter(page.rect, color=area.color)
            writer.append(origin, text, font=font, fontsize=size)
            writer.write_text(page, morph=(origin, pymupdf.Matrix(rotation)))
            page.set_rotation(rotation)

        self.change(run)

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
            area = pymupdf.Rect(rect) * page.derotation_matrix
            self._purge_copies(page.get_text(clip=area))
            page = self.doc[page_no]
            self._drop_objects(page, area)
            page.add_redact_annot(area, fill=(0, 0, 0))
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
            )

        self.change(run)

    def _purge_copies(self, text: str):
        """Buang salinan teks yang disensor dari metadata, bookmark, dan catatan."""
        self.doc.del_xml_metadata()
        lines = [s.strip() for s in text.replace("\xa0", " ").splitlines() if len(s.strip()) >= 3]
        if not lines:
            return
        # shortcut: hanya cocok persis per baris; salinan yang ditulis lain (dan teks tag aksesibilitas) lolos
        # kata utuh saja ("Ani" tidak merusak "Daniel"); garis bawah dianggap pemisah
        words = "|".join(map(re.escape, sorted(lines, key=len, reverse=True)))
        pattern = re.compile(rf"(?<![^\W_])(?:{words})(?![^\W_])", re.IGNORECASE)

        def clean(value):
            return pattern.sub("[disensor]", value) if isinstance(value, str) else value

        meta = self.doc.metadata
        if any(clean(v) != v for v in meta.values()):
            self.doc.set_metadata({k: clean(v) for k, v in meta.items()})
        toc = self.doc.get_toc(simple=False)
        if any(clean(e[1]) != e[1] for e in toc):
            self.doc.set_toc([[e[0], clean(e[1]), *e[2:]] for e in toc])
        for page in self.doc:
            for annot in page.annots():
                info = annot.info
                changed = {k: clean(info[k]) for k in ("content", "title", "subject") if clean(info[k]) != info[k]}
                if changed:
                    annot.set_info(**changed)
                    annot.update()

    # ---------- isi berbahaya ----------
    def sanitize(self):
        """Buang script, perintah menjalankan program, dan lampiran."""

        def run():
            for name in self.doc.embfile_names():
                self.doc.embfile_del(name)
            for page in self.doc:
                for xref in [a.xref for a in page.annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT])]:
                    page.delete_annot(page.load_annot(xref))
            catalog = self.doc.pdf_catalog()
            if self.doc.xref_get_key(catalog, "Names/JavaScript")[0] != "null":
                self.doc.xref_set_key(catalog, "Names/JavaScript", "null")
            for xref, source in list(_objects(self.doc)):
                if not ACTION.search(source):
                    continue
                if self.doc.xref_get_key(xref, "S")[1] in ("/JavaScript", "/Launch"):
                    self.doc.update_object(xref, "<<>>")
                    continue
                for key in ("A", "OpenAction", "AA", "Next"):  # aksi yang ditulis langsung di objek induk
                    kind, value = self.doc.xref_get_key(xref, key)
                    if kind in ("dict", "array") and ACTION.search(value):
                        self.doc.xref_set_key(xref, key, "null")

        self.change(run)

    # ---------- gambar yang bisa digeser ----------
    # Gambar disimpan sebagai anotasi "stamp", bukan dilebur ke isi halaman,
    # sehingga tetap bisa dipindah setelah berkas disimpan dan dibuka lagi.
    def add_image(self, page_no: int, rect, path: str) -> int:
        """Tempel gambar pas di dalam kotak (koordinat view); kembalikan nomor objeknya."""
        with Image.open(path) as source:
            picture = ImageOps.exif_transpose(source).convert("RGBA")
        box = pymupdf.Rect(rect)
        fit = min(box.width / picture.width, box.height / picture.height)
        size = pymupdf.Point(picture.width, picture.height) * fit / 2
        center = (box.tl + box.br) / 2
        box = pymupdf.Rect(center - size, center + size)

        return self.change(lambda: self._stamp(page_no, box, picture))

    def _stamp(self, page_no: int, box, picture) -> int:
        page = self.doc[page_no]
        data = io.BytesIO()
        # dilawan putarannya agar tampak tegak di layar
        picture.rotate(page.rotation, expand=True).save(data, "PNG")
        return page.add_stamp_annot(box * page.derotation_matrix, stamp=data.getvalue()).xref

    # ---------- gambar yang sudah menjadi isi halaman ----------
    def _content_info(self, page_no: int) -> list[dict]:
        """get_image_info tanpa gambar milik anotasi (yang selalu terdaftar paling akhir)."""
        page = self.doc[page_no]
        infos = page.get_image_info(xrefs=True)
        if not infos or (next(page.annots(), None) is None and next(page.widgets(), None) is None):
            return infos
        with pymupdf.open() as bare:
            bare.insert_pdf(self.doc, from_page=page_no, to_page=page_no, annots=False, widgets=False)
            return infos[: len(bare[0].get_image_info())]

    def content_images(self, page_no: int) -> list[tuple]:
        """Gambar di dalam isi halaman yang bisa diangkat: (kunci negatif, kotak view).

        Gambar selebar halaman (hasil scan) tidak termasuk: stempel pada hasil
        scan sudah menjadi satu dengan gambar halamannya.
        """
        page = self.doc[page_no]
        own = {i[0] for i in page.get_images(full=True) if i[9] == 0}
        found = []
        for index, info in enumerate(self._content_info(page_no)):
            a, b, c, d = info["transform"][:4]
            box = pymupdf.Rect(info["bbox"]) * page.rotation_matrix
            straight = a > 0 and d > 0 and abs(b) < 0.01 * a and abs(c) < 0.01 * d
            if info["xref"] in own and straight and abs(box) < 0.6 * abs(page.rect):
                found.append((-(index + 1), box))
        return found

    def _picture(self, xref: int, mask_xref: int):
        """Gambar di dalam PDF -> gambar RGBA, lengkap dengan transparansinya."""

        def read(number):
            pix = pymupdf.Pixmap(self.doc, number)
            if pix.colorspace is not None and pix.colorspace.n != 3 and number == xref:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            mode = {1: "L", 2: "LA", 3: "RGB", 4: "RGBA"}[pix.n]
            return Image.frombytes(mode, (pix.width, pix.height), pix.samples, "raw", mode, pix.stride)

        if pymupdf.Pixmap(self.doc, xref).colorspace is None:
            raise ValueError("Jenis gambar ini belum bisa dipindah")
        picture = read(xref).convert("RGBA")
        if mask_xref:  # topeng transparansi; ukurannya boleh berbeda dari gambarnya
            mask = read(mask_xref).getchannel(0)
            if mask.size != picture.size:
                size = (max(mask.width, picture.width), max(mask.height, picture.height))
                picture, mask = picture.resize(size, Image.LANCZOS), mask.resize(size, Image.LANCZOS)
            picture.putalpha(mask)
        return picture

    def _lift(self, page_no: int, key: int) -> tuple:
        """Cabut satu gambar dari isi halaman; kembalikan (kotak view, gambar tampak)."""
        page = self.doc[page_no]
        page.clean_contents()
        infos = self._content_info(page_no)
        page = self.doc[page_no]
        info = infos[-key - 1]
        xref = info["xref"]
        nth = sum(1 for other in infos[: -key - 1] if other["xref"] == xref)
        entries = [i for i in page.get_images(full=True) if i[0] == xref and i[9] == 0]
        item = entries[0]
        picture = self._picture(xref, item[1])
        box = pymupdf.Rect(info["bbox"]) * page.rotation_matrix

        stream_xref = page.get_contents()[0]
        stream = self.doc.xref_stream(stream_xref)
        # satu gambar bisa dipanggil dengan beberapa nama; hitung semuanya sesuai urutan
        names = b"|".join(re.escape(i[7].encode()) for i in entries)
        calls = list(re.finditer(rb"/(?:" + names + rb")\s+Do(?![^\s])", stream))
        if nth >= len(calls):
            raise ValueError("Gambar ini tidak bisa dipisahkan dari halaman")
        hit = calls[nth]
        self.doc.update_stream(stream_xref, stream[: hit.start()] + stream[hit.end() :])
        return box, picture.rotate(-page.rotation, expand=True)

    def images(self, page_no: int) -> list[tuple]:
        """Objek gambar/stempel di halaman: (nomor objek, kotak view)."""
        page = self.doc[page_no]
        return [
            (a.xref, a.rect * page.rotation_matrix)
            for a in page.annots(types=[pymupdf.PDF_ANNOT_STAMP])
        ]

    def move_image(self, page_no: int, xref: int, rect) -> int:
        """Pindah/ubah ukuran; kembalikan nomor objek (berubah untuk gambar isi halaman)."""

        def run():
            if xref < 0:
                _, picture = self._lift(page_no, xref)
                return self._stamp(page_no, pymupdf.Rect(rect), picture)
            page = self.doc[page_no]
            for annot in page.annots(types=[pymupdf.PDF_ANNOT_STAMP]):
                if annot.xref == xref:
                    annot.set_rect(pymupdf.Rect(rect) * page.derotation_matrix)
                    annot.update()
                    return xref
            raise ValueError("Gambar tidak ditemukan")

        return self.change(run)

    def delete_image(self, page_no: int, xref: int):
        def run():
            if xref < 0:
                self._lift(page_no, xref)
                return
            page = self.doc[page_no]
            for annot in page.annots(types=[pymupdf.PDF_ANNOT_STAMP]):
                if annot.xref == xref:
                    page.delete_annot(annot)
                    return
            raise ValueError("Gambar tidak ditemukan")

        self.change(run)

    def _drop_objects(self, page, area):
        """Sensor juga membuang stempel, catatan, dan kolom formulir yang tertimpa (area belum diputar)."""
        for xref in [a.xref for a in page.annots() if a.rect.intersects(area)]:
            page.delete_annot(page.load_annot(xref))
        for xref in [w.xref for w in page.widgets() if w.rect.intersects(area)]:
            # isian dikosongkan dulu: objek kolomnya bisa tetap tersimpan di dalam berkas
            node = xref
            while node:
                for key in ("V", "DV"):
                    if self.doc.xref_get_key(node, key)[0] != "null":
                        self.doc.xref_set_key(node, key, "null")
                kind, value = self.doc.xref_get_key(node, "Parent")
                node = int(value.split()[0]) if kind == "xref" else 0
            page.delete_widget(page.load_widget(xref))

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

    def stamp(self, template: str, position: str = "bc", size: float = 10, start: int = 1, digits: int = 0):
        """Tulis teks di tepi setiap halaman. {n} = nomor, {total} = jumlah halaman.

        position: t/b (atas/bawah) diikuti l/c/r (kiri/tengah/kanan).
        """

        def run():
            for i, page in enumerate(self.doc):
                label = template.replace("{n}", str(start + i).zfill(digits))
                label = label.replace("{total}", str(len(self.doc)))
                width = pymupdf.get_text_length(label, "helv", size)
                space = page.rect.width - width
                x = {"l": 36, "c": space / 2, "r": space - 36}[position[1]]
                y = 24 + size if position[0] == "t" else page.rect.height - 24
                page.insert_text(
                    pymupdf.Point(x, y) * page.derotation_matrix, label, fontsize=size, rotate=page.rotation
                )

        self.change(run)

    def set_password(self, password: str | None):
        self.password = password or None
        self.dirty = True

    def export_text(self, path: str):
        Path(path).write_text("\f".join(p.get_text() for p in self.doc).replace("\xa0", " "), encoding="utf-8")

    def export_images(self, folder: str, stem: str, dpi: int = 150) -> list[str]:
        files = [os.path.join(folder, f"{stem}_{i + 1:03d}.png") for i in range(len(self.doc))]
        _check_free(files)
        for page, target in zip(self.doc, files):
            page.get_pixmap(dpi=dpi).save(target)
        return files

    def extract_images(self, folder: str, stem: str) -> list[str]:
        """Simpan semua gambar yang ada di dalam dokumen."""
        found, seen = [], set()  # (tujuan, isi)
        for page in self.doc:
            for item in page.get_images(full=True):
                if item[0] in seen:
                    continue
                seen.add(item[0])
                image = self.doc.extract_image(item[0])
                if not image:
                    continue
                target = os.path.join(folder, f"{stem}_gambar_{len(found) + 1:03d}.{image['ext']}")
                found.append((target, image["image"]))
        _check_free(target for target, _ in found)
        for target, data in found:
            Path(target).write_bytes(data)
        return [target for target, _ in found]

    def export_excel(self, path: str):
        """Tabel menjadi sel; halaman tanpa tabel ditulis satu baris per sel."""
        from openpyxl import Workbook

        book = Workbook()
        book.remove(book.active)
        filled = False
        for i, page in enumerate(self.doc):
            sheet = book.create_sheet(f"Halaman {i + 1}")
            rows = []
            for table in page.find_tables().tables:
                columns = [c for c in zip(*table.extract()) if any(c)]  # buang kolom kosong
                rows += [list(row) for row in zip(*columns)] + [[]]
            if not rows:
                rows = [[line] for line in page.get_text().splitlines() if line.strip()]
            for r, row in enumerate(rows, 1):
                for c, value in enumerate(row, 1):
                    if value:
                        cell = sheet.cell(r, c, value.replace("\xa0", " "))
                        cell.data_type = "s"  # jangan ditafsirkan sebagai rumus
                        filled = True
        if not filled:
            raise ValueError("Tidak ada teks di dokumen ini. Untuk hasil scan, jalankan OCR dulu.")
        book.save(path)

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

        with pymupdf.open(stream=self.doc.tobytes(), filetype="pdf") as flat:
            flat.bake(annots=True, widgets=False)  # agar gambar tempelan ikut ke Word
            data = flat.tobytes()
        conv = Converter(stream=data)
        try:
            conv.convert(path)
        finally:
            conv.close()

    def ocr(self, progress=None, pages: list[int] | None = None) -> int:
        """Tambah lapisan teks tak terlihat pada halaman scan agar bisa dicari dan disalin."""

        def run():
            done = 0
            font = pymupdf.Font("helv")
            targets = list(range(len(self.doc))) if pages is None else sorted(set(pages))
            for n, i in enumerate(targets):
                if progress:
                    progress(n, len(targets))
                page = self.doc[i]
                typed = []  # teks biasa di atas scan, mis. nomor halaman
                if page.get_text().strip():
                    # sudah punya lapisan OCR, atau memang halaman teks
                    if any(t["type"] == 3 for t in page.get_texttrace()) or not self.is_scan(i):
                        continue
                    typed = [pymupdf.Rect(r.bbox) * page.rotation_matrix for r in self.text_runs(i)]
                lines = [
                    (text, box)
                    for text, box in self.ocr_lines(i)
                    if not any(abs(box & r) > 0.3 * abs(box) for r in typed if box.intersects(r))
                ]
                rotation = page.rotation
                back = page.derotation_matrix
                page.set_rotation(0)
                for text, box in lines:
                    size = box.width / max(font.text_length(text, 1), 0.01)
                    origin = pymupdf.Point(box.x0, box.y1 - box.height * 0.1) * back
                    writer = pymupdf.TextWriter(page.rect)
                    writer.append(origin, text, font=font, fontsize=size)
                    writer.write_text(page, morph=(origin, pymupdf.Matrix(rotation)), render_mode=3)
                page.set_rotation(rotation)
                done += bool(lines)
            return done

        return self.change(run)

    def search(self, needle: str) -> list[tuple]:
        """Daftar (halaman, rect pada koordinat view)."""
        found = []
        for i, page in enumerate(self.doc):
            for r in page.search_for(needle):
                found.append((i, r * page.rotation_matrix))
        return found
