@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================
echo   Travel Reimbursement Helper - Auto Setup & Launcher
echo ========================================================
echo.

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "!VENV_PY!" (
    "!VENV_PY!" -c "import flask, waitress, docx, pymupdf, PIL, rapidocr_onnxruntime" >nul 2>&1
    if !errorlevel! equ 0 goto :RUN_APP
)

echo [1/3] Checking Python environment...
set "SYS_PY="
py -3.11 --version >nul 2>&1 && set "SYS_PY=py -3.11"
if not defined SYS_PY (py -3.12 --version >nul 2>&1 && set "SYS_PY=py -3.12")
if not defined SYS_PY (py -3.10 --version >nul 2>&1 && set "SYS_PY=py -3.10")
if not defined SYS_PY (python --version >nul 2>&1 && set "SYS_PY=python")

if not defined SYS_PY (
    echo Python 3.10-3.12 not found. Trying to install Python 3.11 via winget...
    where winget >nul 2>&1
    if !errorlevel! equ 0 (
        winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
        echo.
        echo Python 3.11 installed! Please CLOSE this window and double-click this script again.
        pause
        exit /b 0
    ) else (
        echo Please install Python 3.11 from https://www.python.org/downloads/windows/
        echo IMPORTANT: Check 'Add Python to PATH' during installation, then re-run this script.
        start https://www.python.org/downloads/windows/
        pause
        exit /b 1
    )
)

echo Found Python: !SYS_PY!
echo [2/3] Creating local virtual environment (.venv)...
if not exist "!VENV_PY!" (
    !SYS_PY! -m venv .venv
    if !errorlevel! neq 0 (
        echo Failed to create virtual environment.
        pause
        exit /b 1
    )
)

echo [3/3] Installing dependencies from Tsinghua PyPI mirror (first run takes ~1-2 min)...
"!VENV_PY!" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if !errorlevel! neq 0 (
    echo Mirror failed, retrying with default PyPI...
    "!VENV_PY!" -m pip install -r requirements.txt
    if !errorlevel! neq 0 (
        echo Dependency installation failed. Please check your internet connection.
        pause
        exit /b 1
    )
)

:RUN_APP
echo.
echo Starting Travel Reimbursement Helper...
"!VENV_PY!" "%~dp0app.py"
pause
