@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -B backup.py
if errorlevel 1 (
  echo 备份未完成，请检查以上错误。
  pause
  exit /b 1
)
pause
