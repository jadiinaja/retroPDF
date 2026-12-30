# retroPDF

Aplikasi desktop gratis untuk melihat, menggabungkan, dan mengedit PDF di Windows.

## Fitur

- **Halaman:** gabung (append) PDF dan gambar, sisipkan, susun ulang dengan diseret, hapus, putar, ekstrak, pisah.
- **Edit:** ubah teks per baris, tambah teks, stabilo, garis bawah, coret, catatan, kotak, gambar tanda tangan, sensor permanen.
- **Dokumen:** isi formulir, watermark, nomor halaman, password, kompres, cari, cetak.
- **Ekspor:** Word, PowerPoint (satu halaman menjadi satu slide gambar), PNG, teks.
- **OCR:** memerlukan [Tesseract](https://github.com/tesseract-ocr/tesseract) yang dipasang terpisah.

## Menjalankan dari kode sumber

Memerlukan Python 3.

```powershell
pip install -r requirements.txt
python app.py
```

## Membuat retroPDF.exe

```powershell
.\build.ps1
```

Hasilnya ada di `%LOCALAPPDATA%\retroPDF\app\retroPDF`. Salin seluruh folder itu jika ingin dipindahkan.

## Tes

```powershell
python test_core.py
```

## Keterbatasan

- Edit teks tidak menyusun ulang paragraf, dan jenis huruf bisa sedikit berbeda.
- Belum ada tanda tangan digital bersertifikat, perbandingan PDF, PDF/A, dan pembuatan PDF dari dokumen Office.

## Lisensi

retroPDF dirilis di bawah [GNU AGPL-3.0](LICENSE).

Aplikasi ini memakai [PyMuPDF](https://github.com/pymupdf/PyMuPDF), yang berlisensi AGPL-3.0 atau komersial. Pustaka lain mengikuti lisensinya masing-masing.
