@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "data\server.pid" (
  set /p PID=<"data\server.pid"
  taskkill /PID %PID% /F >nul 2>&1
  del "data\server.pid" >nul 2>&1
  echo 已停止 Hermes 项目工作台 (PID %PID%)
) else (
  echo 未找到运行中的工作台 PID 文件
)
