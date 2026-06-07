@echo off
title ROFL Parser Build
cd /d "%~dp0"

echo ================================
echo  ROFL Parser Build (Windows x64)
echo ================================
echo.

dotnet --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] .NET SDK is not installed.
    echo Please install .NET 8.0 SDK from:
    echo https://dotnet.microsoft.com/download
    echo.
    pause
    exit /b 1
)

echo .NET SDK detected.
echo.
echo Building... (first run may take a few minutes)
echo.

dotnet publish -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:PublishTrimmed=false -o publish

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed.
    pause
    exit /b 1
)

echo.
echo [OK] Build complete.
echo.

if exist "publish\rofl_parser.exe" (
    copy /Y "publish\rofl_parser.exe" "..\rofl_parser.exe" >nul
    echo [OK] Copied to bot folder.
)

echo.
pause
