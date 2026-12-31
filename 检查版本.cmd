@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0运行环境\verify.ps1"
set "ret=%errorlevel%"
if not defined MEETING_CLOUD_NO_PAUSE pause
exit /b %ret%
