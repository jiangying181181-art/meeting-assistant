@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0运行环境\start.ps1" doctor
set "ret=%errorlevel%"
if "%ret%"=="0" echo 环境通过。请用 WorkBuddy 打开当前“会议记录”文件夹。豆包工作为可选试用。
if not defined MEETING_CLOUD_NO_PAUSE pause
exit /b %ret%
