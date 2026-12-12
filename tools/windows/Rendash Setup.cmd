@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto try_python
py -3 -m rendash_node setup
goto finish
:try_python
python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto missing_python
python -m rendash_node setup
:finish
if errorlevel 1 (
  echo.
  echo Setup could not open. Read the error above before retrying.
  pause
)
exit /b
:missing_python
echo.
echo Rendash needs Python 3.10 or newer with Tcl/Tk.
echo Install it from https://www.python.org/downloads/windows/ then open Rendash Setup again.
echo Make sure the Python launcher or Add Python to PATH option is enabled in the installer.
choice /c YN /m "Open the official Python downloads page"
if not errorlevel 2 start "" "https://www.python.org/downloads/windows/"
