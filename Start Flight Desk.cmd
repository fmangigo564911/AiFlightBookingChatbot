@echo off
cd /d "%~dp0"
if exist ".venv-desk\Scripts\python.exe" (
    ".venv-desk\Scripts\python.exe" desktop.py
    if errorlevel 1 pause
    exit /b
)
wsl.exe -d Ubuntu --cd "%~dp0." -- sh -c "export QT_QPA_PLATFORM=wayland && exec ~/.local/share/skybot-desk/venv/bin/python desktop.py"
if errorlevel 1 pause
