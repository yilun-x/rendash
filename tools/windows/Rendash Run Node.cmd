@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 goto use_python
py -3 -m rendash_node serve
goto finish
:use_python
python -m rendash_node serve
:finish
echo.
echo Rendash stopped. If setup is incomplete, run Rendash Setup.cmd first.
pause
