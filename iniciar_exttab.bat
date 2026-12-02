@echo off
chcp 65001 >nul
title ExtTab — Extrator de Tabelas
cd /d "%~dp0"

set "PY_CMD=python"
if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
if exist "venv\Scripts\python.exe" set "PY_CMD=venv\Scripts\python.exe"

echo Iniciando ExtTab...
"%PY_CMD%" "robo_app.py"

if %errorlevel% neq 0 (
    echo.
    echo ========================================================
    echo [ERRO] O app fechou com erro! Veja a mensagem acima.
    echo ========================================================
    pause
)