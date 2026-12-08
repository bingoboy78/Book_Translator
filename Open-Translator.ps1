$ErrorActionPreference = 'Stop'
$translatorUiRoot = $PSScriptRoot
$translatorUiUrl = 'http://127.0.0.1:8765'
function Test-TranslatorUi {
    try {
        $translatorUiHealth = Invoke-RestMethod -Uri ($translatorUiUrl + '/api/health') -TimeoutSec 2
        return $translatorUiHealth.app -eq 'local-book-translator'
    } catch { return $false }
}
if (-not (Test-TranslatorUi)) {
    $translatorUiPython = Join-Path $translatorUiRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $translatorUiPython)) { throw 'Локальный Python не найден. Выполните Setup.ps1.' }
    $translatorUiLogs = Join-Path $translatorUiRoot 'logs'
    New-Item -ItemType Directory -Path $translatorUiLogs -Force | Out-Null
    $translatorUiArguments = @('-u','-B','-X','utf8',('"' + (Join-Path $translatorUiRoot 'translator_ui.py') + '"'))
    Start-Process -FilePath $translatorUiPython -ArgumentList $translatorUiArguments -WorkingDirectory $translatorUiRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $translatorUiLogs 'ui-server.log') -RedirectStandardError (Join-Path $translatorUiLogs 'ui-server.error.log')
    for ($translatorUiAttempt = 0; $translatorUiAttempt -lt 30; $translatorUiAttempt++) {
        if (Test-TranslatorUi) { break }
        Start-Sleep -Milliseconds 300
    }
    if (-not (Test-TranslatorUi)) { throw ('Не удалось открыть переводчик. Подробности: ' + (Join-Path $translatorUiLogs 'ui-server.error.log')) }
}
Start-Process $translatorUiUrl
