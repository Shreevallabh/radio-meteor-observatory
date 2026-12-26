@echo off
setlocal
rem Launch the narrowband FM forward-scatter meteor detector.
rem Usage: run_fm_detector.cmd <target_mhz> [gain_db] [threshold_db]
rem Example: run_fm_detector.cmd 107.5 36 1.0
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
set "TARGET_MHZ=%~1"
set "GAIN_DB=%~2"
set "THRESH_DB=%~3"
if "%TARGET_MHZ%"=="" (
    echo Usage: run_fm_detector.cmd ^<target_mhz^> [gain_db] [threshold_db]
    echo Example: run_fm_detector.cmd 107.5 36 1.0
    exit /b 1
)
if "%GAIN_DB%"=="" set "GAIN_DB=36"
if "%THRESH_DB%"=="" set "THRESH_DB=1.0"

"%PY_EXE%" -u "%DET_DIR%meteor_detector_fm.py" --target-mhz %TARGET_MHZ% --gain-db %GAIN_DB% --threshold-db %THRESH_DB%
if not defined NO_PAUSE pause
endlocal
