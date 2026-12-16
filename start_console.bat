@echo off
title Trade surveillance console
cd /d C:\mini-surveillance

echo Checking your AWS sign-in...
aws sts get-caller-identity >nul 2>&1
if errorlevel 1 (
    echo Your AWS sign-in has expired. Signing in now...
    aws login --remote
)

echo Starting the console. Keep this window open - close it to stop the console.
start "" cmd /c "timeout /t 5 >nul & start chrome http://localhost:8501"
streamlit run console.py --server.headless true