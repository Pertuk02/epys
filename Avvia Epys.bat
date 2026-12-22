@echo off
rem Epys dal codice. La prima volta prepara un ambiente Python tutto suo (circa un minuto).
cd /d "%~dp0"
set "ENVDIR=%LOCALAPPDATA%\Epys\buildenv"
if exist "%ENVDIR%\pronto1.txt" goto run
echo Prima volta: preparo Epys, ci vuole circa un minuto...
if exist "%ENVDIR%\Scripts\python.exe" goto deps
py -3.14 -m venv "%ENVDIR%" 2>nul || python -m venv "%ENVDIR%"
if errorlevel 1 goto bad
:deps
"%ENVDIR%\Scripts\python.exe" -m pip install -r requirements.txt --quiet --disable-pip-version-check
if errorlevel 1 goto bad
echo ok> "%ENVDIR%\pronto1.txt"
:run
start "" "%ENVDIR%\Scripts\pythonw.exe" "%~dp0epys\app.py" %*
exit /b 0
:bad
echo.
echo Preparazione non riuscita. Copia il testo qui sopra e mandalo a Claude.
pause
exit /b 1
