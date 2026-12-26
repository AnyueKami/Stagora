@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Stagora - 首次安装（本机配置初始化）
echo ============================================
if not exist "data" mkdir "data"
for %%F in (agents ai-team flow-policy modules) do (
  if not exist "data\%%F.json" (
    copy /Y "data\%%F.example.json" "data\%%F.json" >nul
    echo   已生成 data\%%F.json
  ) else (
    echo   保留已有 data\%%F.json
  )
)
echo.
echo 配置就绪。请确认本机已安装 Hermes 且 Gateway 正在运行，
echo 然后双击 start.bat 启动：http://127.0.0.1:8765
echo 首次上手请先看 docs\使用指南.md（配 Agent → 建项目 → 建卡跑流程）。
echo.
pause
