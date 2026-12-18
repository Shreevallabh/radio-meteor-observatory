@echo off
setlocal
set "PY_EXE=python"
set "DET_DIR=%~dp0"
set "TARGET_MHZ=%~1"
set "GAIN_DB=%~2"
set "THRESH_DB=%~3"
if "%TARGET_MHZ%"=="" (
    echo Usage: run_fm_detector.cmd ^<target_mhz^> [gain_db] [threshold_db]
    echo Example: run_fm_detector.cmd 91.9 28 1.0
    exit /b 1
)
if "%GAIN_DB%"=="" set "GAIN_DB=28"
if "%THRESH_DB%"=="" set "THRESH_DB=1.0"
"%PY_EXE%" -u "%DET_DIR%meteor_detector_fm.py" --target-mhz %TARGET_MHZ% --gain-db %GAIN_DB% --threshold-db %THRESH_DB%
if not defined NO_PAUSE pause
endlocal
