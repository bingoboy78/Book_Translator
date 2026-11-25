@echo off
setlocal DisableDelayedExpansion
rem Drop the published book or its job folder; preserve commas in Explorer paths.
set BOOK_TRANSLATOR_DROP=%*
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Translator.ps1" -Recheck
set "translatorExit=%errorlevel%"
if not "%translatorExit%"=="0" pause
exit /b %translatorExit%
