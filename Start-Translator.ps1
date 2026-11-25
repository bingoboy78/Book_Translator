param([string]$InputFile = '', [switch]$Check, [switch]$Manual, [switch]$Recheck, [switch]$Proofread)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONIOENCODING = 'utf-8'
if (-not $InputFile -and $env:BOOK_TRANSLATOR_DROP) {
    $InputFile = $env:BOOK_TRANSLATOR_DROP.Trim().Trim('"')
}
Remove-Item Env:BOOK_TRANSLATOR_DROP -ErrorAction SilentlyContinue
$translatorRoot = $PSScriptRoot
$translatorPython = Join-Path $translatorRoot '.venv\Scripts\python.exe'
$translatorCli = Join-Path $translatorRoot 'translate_pdf.py'
if (-not (Test-Path -LiteralPath $translatorPython)) { throw 'Нет локального Python. Выполните Setup.ps1, затем запустите снова.' }
Set-Location -LiteralPath $translatorRoot
if ($Check) {
    if ($InputFile) { Write-Output ('INPUT_OK: ' + (Resolve-Path -LiteralPath $InputFile).Path); exit 0 }
    & $translatorPython -B $translatorCli --help; exit $LASTEXITCODE
}
function Invoke-Translator([string[]]$Arguments) {
    $translatorPreviousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $translatorPython -B $translatorCli @Arguments 2>&1 | ForEach-Object { Write-Host $_.ToString() }
        $translatorCommandExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $translatorPreviousPreference }
    if ($translatorCommandExit -ne 0) { throw 'Команда завершилась с ошибкой. Подробности указаны выше и сохранены в логе.' }
}
$translatorLogDirectory = Join-Path $translatorRoot 'logs'
New-Item -ItemType Directory -Path $translatorLogDirectory -Force | Out-Null
$translatorLog = Join-Path $translatorLogDirectory ('launcher-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.log')
Start-Transcript -LiteralPath $translatorLog -Force | Out-Null
try {
Write-Host 'Локальный переводчик книг — PDF / EPUB' -ForegroundColor Cyan
if (-not $Manual) {
    $translatorAutomaticMode = '1'
    if ($Recheck) { $translatorAutomaticMode = '4' }
    if ($Proofread) { $translatorAutomaticMode = '5' }
    if (-not $InputFile -and -not $Recheck -and -not $Proofread) {
        Write-Host '1 — Автоматически перевести новую книгу'
        Write-Host '2 — Продолжить автоматическое задание'
        Write-Host '3 — Ручной режим (старые задания и отдельные команды)'
        Write-Host '4 — Перепроверить замечания готовой книги и собрать новую версию'
        Write-Host '5 — Финальная вычитка всей готовой книги и новая версия'
        $translatorAutomaticMode = Read-Host 'Выберите действие (Enter = 1)'
        if (-not $translatorAutomaticMode) { $translatorAutomaticMode = '1' }
    }
    if ($translatorAutomaticMode -eq '1') {
        if (-not $InputFile) { $InputFile = (Read-Host 'Путь к книге PDF или EPUB').Trim().Trim('"') }
        $translatorSource = (Resolve-Path -LiteralPath $InputFile).Path
        Write-Host 'Автоматически: подготовка, глоссарий, перевод, исправления, финальная вычитка и сборка.'
        Write-Host 'Иллюстрации сохраняются в оригинале. Результаты — в папке translated.'
        Invoke-Translator @('workflow',$translatorSource)
        Write-Host ('Обработка завершена. Результат и замечания указаны выше. Лог: ' + $translatorLog)
        return
    } elseif ($translatorAutomaticMode -in @('2','4','5')) {
        if ($translatorAutomaticMode -in @('4','5') -and $InputFile) {
            $translatorChosenJob = (Resolve-Path -LiteralPath $InputFile).Path
        } else {
        $translatorJobsRoot = Join-Path $translatorRoot 'jobs'
        $translatorJobs = @(Get-ChildItem -LiteralPath $translatorJobsRoot -Directory -Filter 'auto-*' -ErrorAction SilentlyContinue | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'state.sqlite3') } | Sort-Object Name -Descending)
        if (-not $translatorJobs.Count) { throw 'Автоматические задания не найдены. Перетащите книгу на Start-Translator.cmd.' }
        for ($translatorIndex=0; $translatorIndex -lt $translatorJobs.Count; $translatorIndex++) { Write-Host (($translatorIndex+1).ToString() + ' — ' + $translatorJobs[$translatorIndex].Name) }
        $translatorSelected = [int](Read-Host 'Номер задания')
        if ($translatorSelected -lt 1 -or $translatorSelected -gt $translatorJobs.Count) { throw 'Неверный номер' }
        $translatorChosenJob = $translatorJobs[$translatorSelected-1].FullName
        }
        if ($translatorAutomaticMode -eq '5') {
            Write-Host 'Финальная вычитка всей книги. Предыдущий выпуск сохраняется.'
            Invoke-Translator @('workflow-proofread',$translatorChosenJob)
        } elseif ($translatorAutomaticMode -eq '4') {
            Write-Host 'Повторная сверка отмеченных мест. Предыдущая книга сохраняется; результат — в translated.'
            Invoke-Translator @('workflow-recheck',$translatorChosenJob)
        } else {
            Invoke-Translator @('workflow-resume',$translatorChosenJob)
        }
        return
    } elseif ($translatorAutomaticMode -ne '3') { throw 'Неверное действие' }
}
if ($InputFile) {
    $translatorChoice = '1'
    Write-Host ('Открываем книгу: ' + [System.IO.Path]::GetFileName($InputFile))
} else {
    Write-Host '1 — Новая книга (сначала подготовка и проверка)'
    Write-Host '2 — Продолжить существующее задание'
    Write-Host '3 — Открыть отчёт / экспортировать результат'
    $translatorChoice = Read-Host 'Выберите 1, 2 или 3'
}
if ($translatorChoice -eq '1') {
    if (-not $InputFile) { $InputFile = (Read-Host 'Полный путь к PDF или EPUB').Trim('"') }
    $translatorSource = (Resolve-Path -LiteralPath $InputFile).Path
    Write-Host 'Проверяем Ollama и установленную TranslateGemma...'
    $translatorModel = & $translatorPython -B $translatorCli auto-model
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось найти модель. Убедитесь, что Ollama запущена и TranslateGemma установлена.' }
    $translatorModel = $translatorModel.Trim()
    Write-Host ('Модель выбрана автоматически: ' + $translatorModel) -ForegroundColor Green
    $translatorJob = Join-Path $translatorRoot ('jobs\book-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,6))
    $translatorGlossary = (Read-Host 'Глоссарий JSON: путь или Enter без глоссария').Trim('"')
    $translatorPages = ''
    if ([System.IO.Path]::GetExtension($translatorSource) -ieq '.pdf') {
        $translatorPages = Read-Host 'Страницы PDF для пробы, например 18-20 (Enter = вся книга)'
    }
    $translatorArgs = @('prepare',$translatorSource,'--job',$translatorJob,'--model',$translatorModel)
    if ($translatorGlossary) { $translatorArgs += @('--glossary',$translatorGlossary) }
    if ($translatorPages) { $translatorArgs += @('--pages',$translatorPages) }
    Invoke-Translator $translatorArgs
    Write-Host ('Задание сохранено: ' + $translatorJob) -ForegroundColor Green
    Write-Host '1 — Перевести первые 5 блоков для проверки; 2 — Перевести всё; Enter — только подготовка'
    $translatorRun = Read-Host 'Действие'
    if ($translatorRun -eq '1') { Invoke-Translator @('run',$translatorJob,'--limit','5') }
    elseif ($translatorRun -eq '2') { Invoke-Translator @('run',$translatorJob) }
} elseif ($translatorChoice -in @('2','3')) {
    $translatorJobsRoot = Join-Path $translatorRoot 'jobs'
    $translatorJobs = @(Get-ChildItem -LiteralPath $translatorJobsRoot -Directory -ErrorAction SilentlyContinue | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'state.sqlite3') } | Sort-Object Name -Descending)
    if (-not $translatorJobs.Count) { throw 'Задания не найдены. Начните с новой книги.' }
    for ($translatorIndex=0; $translatorIndex -lt $translatorJobs.Count; $translatorIndex++) { Write-Host (($translatorIndex+1).ToString() + ' — ' + $translatorJobs[$translatorIndex].Name) }
    $translatorSelected = [int](Read-Host 'Номер задания')
    if ($translatorSelected -lt 1 -or $translatorSelected -gt $translatorJobs.Count) { throw 'Неверный номер' }
    $translatorJob = $translatorJobs[$translatorSelected-1].FullName
    Invoke-Translator @('status',$translatorJob)
    if ($translatorChoice -eq '2') { Invoke-Translator @('run',$translatorJob) }
} else { exit 0 }
Invoke-Translator @('report',$translatorJob)
Start-Process -FilePath (Join-Path $translatorJob 'review.html')
if ($translatorChoice -eq '3') {
    $translatorExport = Read-Host 'Создать результат? 1 = после автоматических проверок; 2 = черновик с замечаниями; Enter = нет'
    if ($translatorExport -in @('1','2')) {
        $translatorOutput = (Read-Host 'Новый полный путь для результата (тот же формат: PDF или EPUB)').Trim('"')
        $translatorArgs = @('export',$translatorJob,'--output',$translatorOutput)
        if ($translatorExport -eq '2') { $translatorArgs += '--allow-review' }
        Invoke-Translator $translatorArgs
    }
}
Write-Host 'Готово. Путь задания нужен для продолжения после остановки.'
Read-Host 'Нажмите Enter, чтобы закрыть окно'
} catch {
    Write-Host ''
    Write-Host ('Ошибка: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host ('Лог сохранён: ' + $translatorLog)
    Write-Host 'Перевод не продолжен. Если задание уже создано, его прогресс сохранён.'
    Read-Host 'Нажмите Enter, чтобы закрыть окно после чтения ошибки'
    exit 1
} finally {
    Stop-Transcript -ErrorAction SilentlyContinue | Out-Null
}

