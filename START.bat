@echo off
title MnM Auction Watcher
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python is not installed.
  echo Get it from https://www.python.org/downloads/  and tick "Add python.exe to PATH" when installing.
  pause
  exit /b
)

if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: setting things up, this takes a minute...
  %PY% -m venv .venv
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
  if errorlevel 1 (
    echo Setup failed. Check your internet connection and try again.
    pause
    exit /b
  )
)

start "" ".venv\Scripts\pythonw.exe" mnm_auction_watcher.py
