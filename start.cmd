@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  powershell -ExecutionPolicy Bypass -File install.ps1
  if errorlevel 1 pause & exit /b 1
)
start "" .venv\Scripts\pythonw.exe -m koe.desktop
