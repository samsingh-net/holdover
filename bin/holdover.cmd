@echo off
rem holdover for cmd.exe and PowerShell. Tries the py launcher first, then python,
rem so the Microsoft Store "python3" placeholder is never used.
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0holdover" %*
) else (
  python "%~dp0holdover" %*
)
exit /b %errorlevel%
