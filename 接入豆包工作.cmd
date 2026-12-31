@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
call ".\运行脚本.cmd" ".\运行环境\connect_doubao.py"
set "result=%errorlevel%"
popd
if not defined MEETING_CLOUD_NO_PAUSE pause
exit /b %result%
