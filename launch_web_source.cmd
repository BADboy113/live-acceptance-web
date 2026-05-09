@echo off
setlocal
cd /d "%~dp0"
set "PYTHON_HOME=D:\AI_agent\python312_embed"
set "APP_RUNTIME_ROOT=%~dp0runtime"
set "APP_SOURCE_ROOT=%~dp0live_acceptance_web\_internal\app"
cd /d "%~dp0live_acceptance_web\_internal"
"%PYTHON_HOME%\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
endlocal
