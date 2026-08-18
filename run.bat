@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Sanal ortam bulunamadi. Once install.bat dosyasini calistirin.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "app.py"
if errorlevel 1 (
    echo.
    echo Uygulama bir hatayla kapandi. logs\app.log dosyasini inceleyin.
    pause
)
