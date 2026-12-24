@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

if exist ".venv\Scripts\python.exe" goto install
py -3.11 -m venv .venv
if errorlevel 1 goto fail

:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
if not exist ".env" copy ".env.example" ".env" >nul
".venv\Scripts\python.exe" scripts\init_env.py
if errorlevel 1 goto fail
".venv\Scripts\python.exe" ingest.py
if errorlevel 1 goto fail
".venv\Scripts\python.exe" make_users.py
if errorlevel 1 goto fail
echo 준비가 끝났습니다. run.bat 을 실행하세요.
pause >nul
exit /b 0

:fail
echo 실패했습니다. 위의 메시지를 확인하세요.
pause >nul
exit /b 1
