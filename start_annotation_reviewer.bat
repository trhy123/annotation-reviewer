@echo off
setlocal
set "ANNOTATION_REVIEWER_LAUNCH_CWD=%CD%"
cd /d "%~dp0"
set "PYTHONPYCACHEPREFIX=..\.pycache"
set QT_LOGGING_RULES=qt.gui.imageio.warning=false;*.debug=false
where pythonw.exe >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pythonw.exe -X pycache_prefix="%PYTHONPYCACHEPREFIX%" -m app.launch %*
) else (
    python -X pycache_prefix="%PYTHONPYCACHEPREFIX%" -m app.launch %*
)
endlocal
