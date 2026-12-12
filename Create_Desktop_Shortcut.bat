@echo off
rem Double-click to put a "Gear Scout" shortcut (with the app icon) on your desktop.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\create_shortcut.ps1" -InstallDir "%~dp0."
pause
