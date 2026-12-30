# <img src="assets/logo.svg" width="36" alt=""> retroPDF

Aplikasi desktop gratis untuk melihat, menggabungkan, dan mengedit PDF di Windows.

## Fitur

- **Banyak dokumen:** setiap berkas terbuka di tab sendiri (Ctrl+W tutup, Ctrl+Tab pindah).
- **Klik kanan** pada thumbnail atau halaman: salin/tempel antar dokumen, duplikat, ukuran halaman, putar, potong, hapus, ekstrak, OCR, cetak, dan sensor halaman.
- **Halaman:** gabung (append) PDF dan gambar, sisipkan, susun ulang dengan diseret, hapus, putar, potong, ganti, ekstrak, pisah.
- **Edit:** klik tulisan lalu ketik langsung di halaman (termasuk halaman hasil scan), tambah teks, stabilo, garis bawah, coret, catatan, kotak, gambar tanda tangan (bisa digeser dan diubah ukurannya, termasuk gambar yang sudah ada di PDF lewat alat Edit), sensor permanen.
- **Dokumen:** isi formulir, watermark, header/footer, nomor halaman, Bates number, tautan, password, kompres, cari, cetak. Muncul peringatan bila PDF berisi script atau lampiran, dengan tombol Bersihkan (bukan pemindai virus). Juga diingatkan bila halaman dari PDF ber-password masuk ke dokumen tanpa password.
- **Ekspor:** Word, Excel, PowerPoint (satu halaman menjadi satu slide gambar), PNG, teks, dan gambar di dalam dokumen.
- **OCR:** memakai OCR bawaan Windows, tanpa pemasangan tambahan.

## Memasang

Unduh `retroPDF-Setup.exe` dari halaman [Releases](https://github.com/jadiinaja/retroPDF/releases), lalu klik dua kali. Untuk Windows 64-bit.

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

Untuk membuat pemasang `retroPDF-Setup.exe`, pasang [Inno Setup 6](https://jrsoftware.org/isinfo.php), jalankan `build.ps1`, lalu buka `installer.iss` dan pilih Compile.

## Tes

```powershell
python test_core.py
```

## Keterbatasan

- Edit teks dilakukan per baris dan tidak menyusun ulang paragraf, dan jenis huruf bisa sedikit berbeda.
- Belum ada tanda tangan digital bersertifikat, perbandingan PDF, PDF/A, dan pembuatan PDF dari dokumen Office.

## Lisensi

retroPDF dirilis di bawah [GNU AGPL-3.0](LICENSE).

Aplikasi ini memakai [PyMuPDF](https://github.com/pymupdf/PyMuPDF), yang berlisensi AGPL-3.0 atau komersial. Pustaka lain mengikuti lisensinya masing-masing.
