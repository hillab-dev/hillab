@echo off
rem Runs "hillab %HILLAB_ARGS%" with the settings in agent.env beside this file (see
rem deploy\agent\hillab.env.example), and starts it again 10 seconds after it stops.
cd /d "%~dp0"
for /f "usebackq eol=# tokens=1,* delims==" %%a in ("agent.env") do set "%%a=%%b"
rem a task does not read your shell settings: add where winget puts nrfutil
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
:run
hillab %HILLAB_ARGS% >> agent.log 2>&1
powershell -NoProfile -Command Start-Sleep 10
goto run
