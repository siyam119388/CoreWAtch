@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
where python >nul 2>nul && (set PY=python) || (set PY=py)
title CoreWatch Stress Test
%PY% stress_test.py cpu --seconds 15
echo.
pause
