@echo off
title Ultron Multi-Channel Composer
cd /d "%~dp0"
uv run python -m ultron.services.compose_window
if errorlevel 1 pause
