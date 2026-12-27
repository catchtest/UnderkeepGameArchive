@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUNBUFFERED=1"
python.exe -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 (
    py.exe -3 -B -X utf8 "%~dp0builder\archive.py" preview %*
) else (
    python.exe -B -X utf8 "%~dp0builder\archive.py" preview %*
)
set "rc=%errorlevel%"
if not "%rc%"=="0" if "%~1"=="" pause
exit /b %rc%
