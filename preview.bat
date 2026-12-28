@echo off
setlocal
node -e "process.exit(Number(process.versions.node.split('.')[0]) < 22 ? 1 : 0)" >nul 2>&1
if errorlevel 1 (
    echo Local preview requires Node.js 22 or newer.
    echo Install Node.js from https://nodejs.org/ and reopen this window.
    pause
    exit /b 1
)

node "%~dp0UnderkeepGameArchiveBuilder\builder\tools\build.mjs" --serve --open
if errorlevel 1 (
    pause
    exit /b 1
)
