@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "%~dp0temp" mkdir "%~dp0temp"
set "TEMP=%~dp0temp"
set "TMP=%~dp0temp"
py -3 --version >nul 2>&1
if not errorlevel 1 (
    py -3 app.py --open
    pause
    exit /b
)
python --version >nul 2>&1
if not errorlevel 1 (
    python app.py --open
    pause
    exit /b
)
if exist "%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" (
    "%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" app.py --open
    pause
    exit /b
)
echo Python не найден. Установите Python 3.10 или новее и повторите запуск.
pause
