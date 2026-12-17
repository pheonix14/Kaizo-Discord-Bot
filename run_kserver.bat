@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" kserver\app.py %*
) else (
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 kserver\app.py %*
    ) else (
        python kserver\app.py %*
    )
)
set "ERR=%errorlevel%"
if not "%ERR%"=="0" (
    echo.
    echo [Kaizo Control Panel] Exited with code %ERR%.
)
exit /b %ERR%
