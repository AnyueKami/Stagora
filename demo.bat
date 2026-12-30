@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -B tests\browser_demo.py --serve
if errorlevel 1 pause
