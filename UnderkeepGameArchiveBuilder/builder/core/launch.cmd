@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUNBUFFERED=1"
set "entry=%~dp0..\archive.py"
set "python_cmd=python.exe"
python.exe -B -X utf8 "%entry%" --check-python >nul 2>&1
if errorlevel 1 set "python_cmd=py.exe -3"
%python_cmd% -B -X utf8 "%entry%" %*
set "rc=%errorlevel%"
if not "%rc%"=="0" (
    if "%~1"=="" pause
    if "%~1"=="preview" if "%~2"=="" pause
)
exit /b %rc%
