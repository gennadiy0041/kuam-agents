@echo off
rem Ежечасная проверка доступности и сертификатов, без ИИ
chcp 65001 >nul
cd /d "%~dp0"
if not exist logs mkdir logs
set PYTHONIOENCODING=utf-8
python -m site_watchdog check >> "logs\check.log" 2>&1
