@echo off
setlocal
rem Survey all 100 US FM broadcast channels (88.1-107.9 MHz) to find quiet empty channels.
rem
rem Optional overrides (uncomment and set your own paths if not on PATH):
rem set "PY_EXE=C:\path\to\python.exe"
rem set "RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe"
rem set "METEOR_DATA_DIR=C:\path\to\observations"

if not defined PY_EXE (
    where py >nul 2>nul
    if not errorlevel 1 (set "PY_EXE=py") else (set "PY_EXE=python")
)

set "DET_DIR=%~dp0"
if "%~1"=="" (
    "%PY_EXE%" -u "%DET_DIR%scan_fm_band.py" --gain-db 22 --seconds 5
) else (
    "%PY_EXE%" -u "%DET_DIR%scan_fm_band.py" %*
)
if not defined NO_PAUSE pause
endlocal
