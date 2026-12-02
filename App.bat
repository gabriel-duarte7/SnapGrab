@echo off
chcp 65001 >nul
title ExtTab — Extrator de Tabelas
cd /d "%~dp0"

:: Verifica se existe ambiente virtual (.venv ou venv) na pasta
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "robo_app.py"
    exit /b
)
if exist "venv\Scripts\pythonw.exe" (
    start "" "venv\Scripts\pythonw.exe" "robo_app.py"
    exit /b
)

:: Tenta executar sem janela de console usando pythonw / pyw
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "robo_app_2.py"
    exit /b
)

where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw "robo_app.py"
    exit /b
)

:: Fallback: executa com python normal e pausa caso ocorra algum erro
python "robo_app_2.py"
if %errorlevel% neq 0 (
    echo.
    echo [ERRO] Nao foi possivel iniciar o robo_app.py.
    echo Verifique se o Python e as dependencias do requirements.txt estao instalados.
    pause
)