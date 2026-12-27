@echo off
title Ultron WhatsApp Webhook Proxy
cd /d "%~dp0"
uv run python -m ultron.services.whatsapp_proxy
if errorlevel 1 pause
