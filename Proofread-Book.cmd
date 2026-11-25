@echo off
setlocal DisableDelayedExpansion
set BOOK_TRANSLATOR_DROP=%*
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Translator.ps1" -Proofread
set "translatorExit=%errorlevel%"
if not "%translatorExit%"=="0" pause
exit /b %translatorExit%
