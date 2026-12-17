@echo off
chcp 65001 >nul
title OpenCode Pocket
cd /d "%~dp0"
python -m pocket tui
echo.
pause
