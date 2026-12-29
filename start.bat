@echo off
cd /d "%~dp0"

if not exist ".venv" (
    echo Creating Python virtual environment...
    python -m venv .venv
    .venv\Scripts\pip install --upgrade pip
    .venv\Scripts\pip install -r requirements.txt
)

if "%PORT%"=="" set PORT=8080
echo Starting RDownload at http://localhost:%PORT%
.venv\Scripts\uvicorn app:app --host 0.0.0.0 --port %PORT%
