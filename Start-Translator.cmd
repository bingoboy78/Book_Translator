@echo off
setlocal DisableDelayedExpansion
rem Keep the complete Explorer argument: %%1 splits unquoted names at commas.
set BOOK_TRANSLATOR_DROP=%*
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Translator.ps1"
set "translatorExit=%errorlevel%"
if not "%translatorExit%"=="0" pause
exit /b %translatorExit%
