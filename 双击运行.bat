@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "EXE="
for /f "delims=" %%F in ('dir /b /a:d /o:-n "output\个人账本*" 2^>nul') do (
    if not defined EXE if exist "output\%%F\个人账本.exe" set "EXE=output\%%F\个人账本.exe"
)
if not defined EXE if exist "output\个人账本\个人账本.exe" set "EXE=output\个人账本\个人账本.exe"
if defined EXE (
    start "" "%EXE%"
    exit /b 0
)
if exist ".venv312\Scripts\python.exe" (
    ".venv312\Scripts\python.exe" main.py
) else (
    python main.py
)
if errorlevel 1 (
    echo.
    echo Run failed. Please make sure Python and dependencies are installed:
    echo     pip install -r requirements.txt
    pause
)