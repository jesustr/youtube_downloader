@echo off
setlocal
cd /d "%~dp0"

echo Python 3.11 veya daha yeni bir surum denetleniyor...
set "PYTHON_CMD="

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 set "PYTHON_CMD=py -3"

if not defined PYTHON_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo.
    echo HATA: Python 3.11 veya daha yeni bir surum bulunamadi.
    echo https://www.python.org/downloads/windows/ adresinden Python kurun.
    echo Kurulumda "Add Python to PATH" secenegini isaretleyin.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Sanal ortam olusturuluyor...
    %PYTHON_CMD% -m venv ".venv"
    if errorlevel 1 goto :error
)

echo Gerekli paketler kuruluyor...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r "requirements.txt"
if errorlevel 1 goto :error

if not exist "bin" mkdir "bin"

where deno >nul 2>&1
if errorlevel 1 (
    if not exist "bin\deno.exe" (
        echo YouTube JavaScript dogrulamasi icin Deno kuruluyor...
        where winget >nul 2>&1
        if errorlevel 1 (
            echo HATA: winget bulunamadi.
            echo Deno'yu https://deno.com/ adresinden kurun veya deno.exe dosyasini bin klasorune koyun.
            goto :error
        )
        winget install --id DenoLand.Deno --exact --scope user --silent --accept-package-agreements --accept-source-agreements
        if errorlevel 1 goto :error
    )
)

if not exist "downloads" mkdir "downloads"
if not exist "temp" mkdir "temp"
if not exist "logs" mkdir "logs"

echo.
echo Kurulum tamamlandi. Uygulamayi run.bat ile baslatabilirsiniz.
pause
exit /b 0

:error
echo.
echo Kurulum sirasinda bir hata olustu. Yukaridaki mesaji inceleyin.
pause
exit /b 1
