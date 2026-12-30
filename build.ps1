# Membuat retroPDF.exe di %LOCALAPPDATA%\retroPDF\app (di luar OneDrive).
# Jalankan dari PowerShell:  .\build.ps1
$ErrorActionPreference = 'Stop'
$base = Join-Path $env:LOCALAPPDATA 'retroPDF'
$python = Join-Path $base 'venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    python -m venv (Join-Path $base 'venv')
    & $python -m pip install -q -r (Join-Path $PSScriptRoot 'requirements.txt')
}

$exclude = 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtQml', 'PySide6.QtQuick',
    'onnxruntime', 'pymupdf.layout', 'pymupdf4llm', 'tkinter' | ForEach-Object { '--exclude-module', $_ }

& $python -m PyInstaller --noconfirm --log-level WARN --windowed --name retroPDF `
    --distpath "$base\app" --workpath "$base\build" --specpath "$base\build" `
    --icon "$PSScriptRoot\assets\logo.ico" --add-data "$PSScriptRoot\assets\logo.ico;assets" `
    --collect-submodules winrt @exclude (Join-Path $PSScriptRoot 'app.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller gagal' }

# Buang bagian yang tidak dipakai aplikasi
$internal = "$base\app\retroPDF\_internal"
$unused = 'cv2\opencv_videoio_ffmpeg*.dll', 'pymupdf\layout', 'PySide6\opengl32sw.dll',
    'PySide6\Qt6Quick.dll', 'PySide6\Qt6Qml*.dll', 'PySide6\Qt6Pdf.dll',
    'PySide6\plugins\imageformats\qpdf.dll', 'PySide6\plugins\platforminputcontexts', 'PySide6\translations'
foreach ($item in $unused) {
    $path = Join-Path $internal $item
    if (Test-Path $path) { Remove-Item $path -Recurse -Force }
}

$size = (Get-ChildItem "$base\app\retroPDF" -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
'Selesai: {0}\app\retroPDF\retroPDF.exe ({1:N0} MB)' -f $base, $size
