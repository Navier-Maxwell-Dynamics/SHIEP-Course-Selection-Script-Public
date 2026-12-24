@echo off
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 goto try_python
where pyw >nul 2>nul
if errorlevel 1 (
    start "" py -3 "%~dp0gui.py"
) else (
    start "" pyw -3 "%~dp0gui.py"
)
goto :eof

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 goto no_python
where pythonw >nul 2>nul
if errorlevel 1 (
    start "" python "%~dp0gui.py"
) else (
    start "" pythonw "%~dp0gui.py"
)
goto :eof

:no_python
echo Python 3.12+ was not found.
echo Please install it from https://www.python.org/downloads/
echo During installation, check "Add python.exe to PATH".
pause
exit /b 1
