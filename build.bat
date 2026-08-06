@echo off
REM Builds "Precision Pump Control.exe" for handing off to a client.
REM Run this from the project root (double-click it, or run it in Command
REM Prompt) on a normal Windows machine with Python already installed.

echo.
echo [1/3] Installing build dependencies...
pip install -r requirements.txt pyinstaller pillow
if errorlevel 1 goto :error

echo.
echo [2/3] Building icon.ico from frontend\img\logo.jpeg...
python build_icon.py
if errorlevel 1 goto :error

echo.
echo [3/3] Running PyInstaller (this can take a minute or two)...
pyinstaller PrecisionPumpControl.spec --noconfirm
if errorlevel 1 goto :error

echo.
echo ============================================================
echo   Done. Your exe is at:  dist\Precision Pump Control.exe
echo   That single file is what you hand to the client.
echo ============================================================
pause
goto :eof

:error
echo.
echo Build failed - scroll up to see which step errored.
pause
