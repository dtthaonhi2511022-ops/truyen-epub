@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Dang cai thu vien (chi lan dau)...
python -m pip install -r requirements.txt -q
if errorlevel 1 (
  echo.
  echo Chua co Python? Tai tai https://www.python.org/downloads/ va nho tick "Add Python to PATH".
  pause
  exit /b
)
python app.py
pause
