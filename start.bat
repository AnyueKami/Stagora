@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Hermes 项目工作台（阶段 0）
echo   http://127.0.0.1:8765
echo   关闭本窗口或运行 stop.bat 即可停止
echo ============================================
start "" "http://127.0.0.1:8765"
python server.py
pause
