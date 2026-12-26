@echo off
echo 🚀 Starting SortSense Setup for Windows...

:: 1. Check Python
python --version >nul 2>&1
IF %ERRORLEVEL% NEQ 0 (
    echo ❌ Python 3 is not installed or not in your system PATH. 
    echo Please install Python from https://www.python.org/downloads/
    exit /b 1
)

:: 2. Virtual Environment Setup
echo 📦 Setting up Python virtual environment...
IF NOT EXIST ".venv\" (
    python -m venv .venv
)

:: Activate venv and install dependencies
call .venv\Scripts\activate.bat
echo 📥 Installing Python dependencies...
python -m pip install --upgrade pip
pip install -r requirements.txt

echo.
echo ✅ Setup Complete!
echo --------------------------------------------------------
echo To launch the SortSense UI, run:
echo   .venv\Scripts\activate
echo   python -m app.gui
echo --------------------------------------------------------
echo Optional local AI (not needed for any core feature): see INSTALL.md
pause
