@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

if not exist "data\rag.db" goto missing
start "RAG API" ".venv\Scripts\python.exe" -m uvicorn api:app --host 127.0.0.1 --port 8000
start "" cmd /c "timeout /t 20 >nul & start http://127.0.0.1:8501"
".venv\Scripts\python.exe" -m streamlit run app.py --server.headless true --server.address 127.0.0.1 --server.port 8501
exit /b 0

:missing
echo 먼저 setup.bat 을 실행하세요.
pause >nul
exit /b 1
