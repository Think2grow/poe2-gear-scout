@echo off
rem Owner only: publish a new Gear Scout version to GitHub (players get it via the Update button).
cd /d "%~dp0"
py -3 publish.py %*
pause
