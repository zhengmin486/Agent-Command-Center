@echo off
setlocal
set "ROOT=%~dp0"
set "ENTRY=%ROOT%prototype\acc.py"
if exist "%ROOT%.venv\Scripts\python.exe" (
  "%ROOT%.venv\Scripts\python.exe" "%ENTRY%" %*
  exit /b %ERRORLEVEL%
)
where py >nul 2>nul
if not errorlevel 1 (
  py -3 "%ENTRY%" %*
  exit /b %ERRORLEVEL%
)
python "%ENTRY%" %*
exit /b %ERRORLEVEL%