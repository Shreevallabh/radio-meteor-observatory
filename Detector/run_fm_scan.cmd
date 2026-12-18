@echo off
setlocal
set "PY_EXE=python"
set "DET_DIR=%~dp0"
if "%~1"=="" (
    "%PY_EXE%" -u "%DET_DIR%scan_fm_band.py" --gain-db 22 --seconds 5
) else (
    "%PY_EXE%" -u "%DET_DIR%scan_fm_band.py" %*
)
if not defined NO_PAUSE pause
endlocal
