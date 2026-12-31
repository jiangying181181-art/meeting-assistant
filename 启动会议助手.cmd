@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0运行环境\start.ps1" record %*
set "ret=%errorlevel%"
if not "%ret%"=="0" if not defined MEETING_CLOUD_NO_PAUSE pause
exit /b %ret%
