@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Stagora · 四环节工作台
echo   http://127.0.0.1:8765
echo   关闭本窗口或运行 stop.bat 即可停止
echo ============================================
start "" "http://127.0.0.1:8765"
python server.py
pause
