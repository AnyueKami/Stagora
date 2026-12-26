@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "STAMP=%DATE:~0,4%%DATE:~5,2%%DATE:~8,2%_%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%"
set "STAMP=%STAMP: =0%"
set "DEST=%~dp0backups\%STAMP%"
if not exist "%~dp0backups" mkdir "%~dp0backups"
if not exist "%DEST%" mkdir "%DEST%"
echo 正在备份 Stagora 工作台数据到 %DEST% ...
xcopy /E /I /H /Y "%~dp0data\*" "%DEST%\data\" >nul
if exist "%LOCALAPPDATA%\hermes\kanban\boards" (
  xcopy /E /I /H /Y "%LOCALAPPDATA%\hermes\kanban\boards\*" "%DEST%\hermes-boards\" >nul
)
echo 备份完成：%DEST%
echo 恢复方法：停止服务（stop.bat），把备份里的 data 覆盖回本目录 data，把 hermes-boards 覆盖回 %%LOCALAPPDATA%%\hermes\kanban\boards，再运行 start.bat。
pause
