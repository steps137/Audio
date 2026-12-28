@echo off
setlocal
set "CAPTIONS_PYTHONW=%~dp0.cache\task-003\venv\Scripts\pythonw.exe"
if not exist "%CAPTIONS_PYTHONW%" (
    echo Set up the captions environment first. See captions\README.md.
    pause
    exit /b 1
)
pushd "%~dp0" || exit /b 1
start "" "%CAPTIONS_PYTHONW%" -B -m captions %*
popd
