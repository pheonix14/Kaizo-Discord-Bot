@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" main.py %*
) else (
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 main.py %*
    ) else (
        python main.py %*
    )
)
set "ERR=%errorlevel%"
if not "%ERR%"=="0" (
    echo.
    echo [Kaizo Bot] Exited with code %ERR%.
)
exit /b %ERR%
