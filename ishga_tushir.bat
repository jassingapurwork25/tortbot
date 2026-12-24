@echo off
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python topilmadi. python.org saytidan Python 3.13 o'rnating.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
if errorlevel 1 goto xato
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto xato
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Do'kon manzili: http://localhost:8080
echo To'xtatish uchun shu oynada Ctrl+C bosing.
start "" /b cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:8080"
".venv\Scripts\python.exe" main.py
pause
exit /b 0
:xato
echo Xato chiqdi. Yuqoridagi yozuvni Claude'ga yuboring.
pause
exit /b 1
