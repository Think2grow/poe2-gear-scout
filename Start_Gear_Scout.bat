@echo off
where pyw >nul 2>nul && (start "" pyw -3 "%~dp0poe2_gear_scout.py" & exit /b)
where pythonw >nul 2>nul && (start "" pythonw "%~dp0poe2_gear_scout.py" & exit /b)
echo Python is not installed.
echo Open a terminal and run:  winget install Python.Python.3.12
echo Then double-click this file again.
pause
