@echo off
chcp 65001 >nul
rem Assistente de licencas com modelos - uso interno JKControl
cd /d "%~dp0..\.."
python_runtime\python.exe tools\licenca\nova_licenca.py %*
echo.
pause
