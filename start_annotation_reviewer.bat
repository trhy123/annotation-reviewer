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
    where python.exe >nul 2>nul
    if errorlevel 1 goto no_python
    python -X pycache_prefix="%PYTHONPYCACHEPREFIX%" -m app.launch %*
)
endlocal
exit /b

:no_python
set "STARTUP_LOG=%~dp0annotation_reviewer_startup_error.log"
>>"%STARTUP_LOG%" echo [%date% %time%] Annotation Reviewer startup failed. Python was not found on PATH.
if errorlevel 1 (
    set "STARTUP_LOG=%TEMP%\annotation_reviewer_startup_error.log"
    >>"%TEMP%\annotation_reviewer_startup_error.log" echo [%date% %time%] Annotation Reviewer startup failed. Python was not found on PATH.
)
echo Python was not found on PATH. Details: "%STARTUP_LOG%"
pause
exit /b 1
