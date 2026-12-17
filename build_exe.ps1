# Build Windows executables for he2midi (CLI + GUI).
# Uses --noupx to avoid Windows Defender false positives and verifies zero
# unwanted dependencies (rtmidi, pytest, test fixtures, or bundled Wooting SDK DLLs).

param(
    [string]$Python = "",
    [switch]$SkipVerify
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
    --exclude-module pytest `
    --exclude-module _pytest `
    --exclude-module pluggy `
    --exclude-module iniconfig `
    --exclude-module tests `
    --exclude-module rtmidi `
    cli_main.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed while building he2midi-cli.exe (exit code $LASTEXITCODE)"
}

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
    --add-data "assets/icon.png;assets" `
    --collect-data customtkinter `
    --exclude-module flet `
    --exclude-module mido `
    --exclude-module httpx `
    --exclude-module anyio `
    --exclude-module pytest `
    --exclude-module _pytest `
    --exclude-module pluggy `
    --exclude-module iniconfig `
    --exclude-module tests `
    --exclude-module rtmidi `
    main.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed while building he2midi.exe (exit code $LASTEXITCODE)"
}

if (-not $SkipVerify) {
    Write-Host "`n[Verify] Inspecting PyInstaller PYZ/PKG manifests..." -ForegroundColor Cyan
    $verifyScript = @'
import ast, pathlib, sys

forbidden_mods = ('rtmidi', 'pytest', '_pytest', 'pluggy', 'tests')
forbidden_files = ('_rtmidi', 'python_rtmidi', 'pytest', 'wooting_analog_wrapper', 'fixtures')

for target in ('he2midi-cli', 'he2midi'):
    pyz = ast.literal_eval((pathlib.Path('build') / target / 'PYZ-00.toc').read_text(encoding='utf-8'))
    pkg = ast.literal_eval((pathlib.Path('build') / target / 'PKG-00.toc').read_text(encoding='utf-8'))

    mod_names = [name for name, _, _ in pyz[1]]
    bad_mods = [
        m for m in mod_names
        if m.split('.')[0].lower() in forbidden_mods
    ]
    if bad_mods:
        print(f'ERROR: Forbidden Python modules in {target}: {bad_mods}', file=sys.stderr)
        sys.exit(1)

    pkg_entries = [str(entry[0]).lower() + ' ' + str(entry[1]).lower() for entry in pkg[2]]
    bad_files = [
        f'{pat} -> {e}'
        for pat in forbidden_files
        for e in pkg_entries
        if pat in e
    ]
    if bad_files:
        print(f'ERROR: Forbidden bundled files in {target}: {bad_files}', file=sys.stderr)
        sys.exit(1)

    if not any('hid.' in str(entry[0]).lower() and str(entry[2]) == 'EXTENSION' for entry in pkg[2]):
        print(f'ERROR: hidapi extension missing from {target}', file=sys.stderr)
        sys.exit(1)

gui_pkg = ast.literal_eval((pathlib.Path('build') / 'he2midi' / 'PKG-00.toc').read_text(encoding='utf-8'))
gui_names = [str(entry[0]).replace('\\', '/').lower() for entry in gui_pkg[2]]
for asset in ('assets/icon.ico', 'assets/icon.png'):
    if asset not in gui_names:
        print(f'ERROR: Missing asset {asset} in he2midi GUI bundle', file=sys.stderr)
        sys.exit(1)

print('Manifest audit passed: zero rtmidi/pytest/fixtures/wooting_analog_wrapper; hidapi & icons verified.')
'@
    & $Python -c $verifyScript
    if ($LASTEXITCODE -ne 0) {
        throw "Build manifest verification failed."
    }

    Write-Host "`n[Verify] Smoke-testing frozen he2midi-cli.exe..." -ForegroundColor Cyan
    & .\dist\he2midi-cli.exe --version
    if ($LASTEXITCODE -ne 0) {
        throw "he2midi-cli.exe --version failed."
    }
    $diagJson = & .\dist\he2midi-cli.exe diagnose --json
    if ($LASTEXITCODE -ne 0) {
        throw "he2midi-cli.exe diagnose --json failed."
    }
    $diag = $diagJson | ConvertFrom-Json
    if (-not $diag.hid.ok) {
        throw "Frozen he2midi-cli.exe reported hidapi error: $($diag.hid.error)"
    }
    if ($diag.registered_hid_protocols.Count -lt 8) {
        throw "Expected >= 8 registered HID protocols in frozen CLI, found $($diag.registered_hid_protocols.Count)"
    }
    Write-Host ("Frozen CLI diagnose OK: {0} HID protocols registered, hidapi OK ({1} interfaces)." -f $diag.registered_hid_protocols.Count, $diag.hid.total_interfaces) -ForegroundColor Green
}

Write-Host "`nBuild complete! Output files:" -ForegroundColor Green
Get-Item .\dist\he2midi-cli.exe, .\dist\he2midi.exe | Select-Object Name, @{Name="SizeMB";Expression={[math]::Round($_.Length / 1MB, 2)}}, FullName
