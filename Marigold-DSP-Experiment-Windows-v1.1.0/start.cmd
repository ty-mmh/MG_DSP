@echo off
setlocal
pushd "%~dp0" || goto :path_error
py -3 -c "import sys; sys.exit(sys.version_info < (3,7))" >nul 2>nul
if not errorlevel 1 goto :use_py
python -c "import sys; sys.exit(sys.version_info < (3,7))" >nul 2>nul
if not errorlevel 1 goto :use_python
echo Python 3.7 or newer is required. Install Python 3 and reopen start.cmd.
goto :error

:use_py
py -3 serve.py %*
goto :finished

:use_python
python serve.py %*

:finished
if errorlevel 1 goto :error
popd
exit /b 0

:error
popd
pause
exit /b 1

:path_error
echo Could not open the extracted application folder.
pause
exit /b 1
