@echo off
title Audiobook Creator Server
echo ==============================================
echo       Starting Audiobook Creator...
echo ==============================================
echo.
echo Launching web browser at http://127.0.0.1:8000 ...
start http://127.0.0.1:8000
echo.
echo Starting FastAPI server...
python -m uvicorn main:app
pause
