@echo off
title ZeroCode Bridge
cd /d "%~dp0"

set "WORKSPACE=%~1"
if not "%WORKSPACE%"=="" (
    set "ZEROCODE_WORKSPACE=%WORKSPACE%"
)

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ZeroCode] Python 3.9+ not found on PATH. Please install Python from https://www.python.org/downloads/
    pause
    exit /b 1
)

python -c "import websockets" >nul 2>nul
if %errorlevel% neq 0 (
    echo [ZeroCode] Installing websockets...
    python -m pip install --user websockets
)

echo [ZeroCode] Starting bridge on ws://127.0.0.1:17614 ...
python "%~dp0bridge.py"
pause
