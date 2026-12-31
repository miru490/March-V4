@echo off
setlocal
if /i not "%~1"=="--demo" if /i not "%~1"=="--live" exit /b 2
set "EXE=%MARCH_OPEN_PYTHON%"
if not defined EXE if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set "EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not defined EXE set "EXE=python.exe"
"%EXE%" -I -B -S -X utf8 -c "import sys,tkinter; assert sys.version_info[:2] >= (3,13)" >nul 2>nul
if errorlevel 1 (
    echo Install Python 3.14 for Windows with Tcl/Tk or set MARCH_OPEN_PYTHON to python.exe.
    pause
    exit /b 1
)
"%EXE%" -I -B -S -X utf8 "%~dp0..\app\window.py" %1
if errorlevel 1 (
    echo March Open could not start. Review the error above.
    pause
    exit /b 1
)
exit /b 0
