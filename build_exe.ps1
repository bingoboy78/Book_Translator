$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtual environment not found at $python. Run Setup.ps1 first."
}

$ErrorActionPreference = 'Continue'
& $python -m PyInstaller --version *> $null
$hasPyInstaller = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = 'Stop'
if (-not $hasPyInstaller) {
    Write-Host 'Installing PyInstaller into .venv...'
    & $python -m pip install 'pyinstaller>=6.0,<7.0'
    if ($LASTEXITCODE -ne 0) { throw 'Failed to install PyInstaller.' }
}

Write-Host 'Building dist\BookTranslator\BookTranslator.exe (onedir)...'
& $python -m PyInstaller --noconfirm --clean (Join-Path $root 'BookTranslator.spec')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

Write-Host ('Build complete: ' + (Join-Path $root 'dist\BookTranslator\BookTranslator.exe'))
