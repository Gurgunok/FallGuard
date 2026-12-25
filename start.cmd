@echo off
setlocal
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Не найдена среда .venv рядом с приложением.
  echo Установите зависимости по инструкции README.md.
  exit /b 2
)
"%~dp0.venv\Scripts\python.exe" -X utf8 "%~dp0src\app.py" %*
exit /b %errorlevel%
