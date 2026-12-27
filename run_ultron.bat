@echo off
title Ultron (Ultron) Copilot
cd /d "%~dp0"
echo ============================================================
echo Starting Ultron Assistant on Windows...
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_ultron.ps1"
pause
