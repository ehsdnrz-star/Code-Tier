@echo off
title CODE Clan Bot
cd /d "%~dp0"

echo ================================
echo  CODE Clan Bot
echo ================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed.
    echo Please install Python from https://python.org
    pause
    exit /b 1
)

echo [1/2] Installing required packages...
python -m pip install -r requirements.txt -q

echo [2/2] Starting bot...
echo.
python bot.py

echo.
echo ================================
echo Bot stopped. Check error message above.
echo ================================
pause
