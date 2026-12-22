@echo off
rem Панель агентов на этом компьютере: http://127.0.0.1:8800
chcp 65001 >nul
cd /d "%~dp0"
python -m kuam_core serve
pause
