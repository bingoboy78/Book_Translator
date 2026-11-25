param([string]$PythonPath = '')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not $PythonPath) {
    $translatorLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($translatorLauncher) {
        $translatorCandidate = & $translatorLauncher.Source -3 -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0) { $PythonPath = $translatorCandidate }
    }
}
if (-not $PythonPath) {
    $translatorBundled = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
    if (Test-Path -LiteralPath $translatorBundled) { $PythonPath = $translatorBundled }
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) { throw 'Установите Python 3.12 или передайте -PythonPath с путём к python.exe.' }
& $PythonPath -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ required"'
if ($LASTEXITCODE -ne 0) { throw 'Неподдерживаемый Python' }
$translatorEnvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $translatorEnvPython)) {
    & $PythonPath -m venv (Join-Path $PSScriptRoot '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать .venv' }
}
& $translatorEnvPython -m pip install -r (Join-Path $PSScriptRoot 'requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'Установка зависимостей не завершена' }
Write-Host 'Окружение готово. Модели Ollama не устанавливались. Запустите Start-Translator.cmd.'

