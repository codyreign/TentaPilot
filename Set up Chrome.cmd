@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
python -I -B clients\scripts\chrome_setup.py --check
if errorlevel 1 goto unavailable
if /i "%~1"=="--check" goto done
start "" pythonw -I -B clients\scripts\chrome_setup.py
if errorlevel 1 goto unavailable
:done
popd
exit /b 0
:unavailable
echo Setup needs Python 3 with Tk and a complete checkout.
echo You can also load the extension folder in Chrome. See README.md.
if /i not "%~1"=="--check" pause
popd
exit /b 1
