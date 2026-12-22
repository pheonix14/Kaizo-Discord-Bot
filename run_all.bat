@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
    start "Kaizo Bot" cmd /k ""%~dp0.venv\Scripts\python.exe" main.py --mode bot"
    "%~dp0.venv\Scripts\python.exe" kserver\app.py %*
    exit /b
)

where py >nul 2>&1
if %errorlevel%==0 (
    start "Kaizo Bot" cmd /k "py -3 main.py --mode bot"
    py -3 kserver\app.py %*
    exit /b
)

start "Kaizo Bot" cmd /k "python main.py --mode bot"
python kserver\app.py %*
