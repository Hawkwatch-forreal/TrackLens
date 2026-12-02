@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -m streamlit run dashboard.py --server.address 127.0.0.1 --server.headless false --server.showEmailPrompt false --browser.gatherUsageStats false
if errorlevel 1 pause

