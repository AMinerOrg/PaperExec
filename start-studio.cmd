@echo off
setlocal
cd /d "%~dp0"
if not exist ".studio-venv\Scripts\python.exe" (
    echo Please follow the setup steps in studio\README.md first.
    pause
    exit /b 1
)
".studio-venv\Scripts\python.exe" -X utf8 studio.py
if errorlevel 1 pause
