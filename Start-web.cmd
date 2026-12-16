@echo off
setlocal
set "BOT_FILE=%~dp0web_chat.py"
set "PYTHON311=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"

if exist "%PYTHON311%" (
    "%PYTHON311%" -B -X utf8 "%BOT_FILE%"
    goto finished
)

py -3.11 --version >nul 2>&1
if not errorlevel 1 (
    py -3.11 -B -X utf8 "%BOT_FILE%"
    goto finished
)

python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 (
    python -B -X utf8 "%BOT_FILE%"
    goto finished
)

echo Python 3.11 or newer was not found.
pause
exit /b 1

:finished
set "BOT_EXIT=%ERRORLEVEL%"
if not "%BOT_EXIT%"=="0" pause
exit /b %BOT_EXIT%
