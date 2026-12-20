@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
where python >nul 2>nul && (set PY=python) || (set PY=py)
title CoreWatch
%PY% -m pip install -q -r requirements.txt
%PY% CoreWatch.py
echo.
pause
