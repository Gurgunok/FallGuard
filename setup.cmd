@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" -I -X utf8 "%~dp0tools\setup_windows.py" %*
) else (
  py -3.14 -I -c "import sys; sys.exit(sys.version_info[:2] != (3,14))" >nul 2>nul
  if not errorlevel 1 (
    py -3.14 -I -X utf8 "%~dp0tools\setup_windows.py" %*
  ) else (
    python -I -c "import sys; sys.exit(sys.version_info[:2] != (3,14))" >nul 2>nul
    if errorlevel 1 (
      echo Нужен CPython 3.14 для Windows x64 с Tcl/Tk, pip и venv. Проверьте команды py -3.14 и python.
      exit /b 2
    )
    python -I -X utf8 "%~dp0tools\setup_windows.py" %*
  )
)
exit /b %errorlevel%
