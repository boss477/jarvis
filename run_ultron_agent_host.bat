@echo off
title Ultron Persistent Channel Agent
cd /d "%~dp0"
echo Starting Ultron dashboard and channel agent. WhatsApp credentials are optional for local control.
uv run python -m ultron.services.agent_host
if errorlevel 1 pause
