# Build Windows executables for he2midi (CLI + GUI)
# Uses --noupx to avoid Windows Defender false positives.

param(
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"

if (-not $Python) {
    if (Test-Path ".\.venv\Scripts\python.exe") {
        $Python = ".\.venv\Scripts\python.exe"
    } else {
        $Python = "python"
    }
}

Write-Host "`n[1/2] Building he2midi-cli.exe (lightweight CLI, zero GUI deps)..." -ForegroundColor Cyan
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --console `
    --noupx `
    --name he2midi-cli `
    --icon assets/icon.ico `
    --exclude-module tkinter `
    --exclude-module customtkinter `
    --exclude-module darkdetect `
    --exclude-module flet `
    --exclude-module mido `
    --exclude-module httpx `
    --exclude-module anyio `
    cli_main.py

Write-Host "`n[2/2] Building he2midi.exe (CustomTkinter GUI + tray)..." -ForegroundColor Cyan
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --noupx `
    --name he2midi `
    --icon assets/icon.ico `
    --add-data "assets/icon.ico;assets" `
    --collect-data customtkinter `
    --exclude-module flet `
    --exclude-module mido `
    --exclude-module httpx `
    --exclude-module anyio `
    main.py

Write-Host "`nBuild complete! Output files:" -ForegroundColor Green
Get-Item .\dist\he2midi-cli.exe, .\dist\he2midi.exe | Select-Object Name, @{Name="SizeMB";Expression={[math]::Round($_.Length / 1MB, 2)}}, FullName
