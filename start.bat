@echo off
setlocal EnableExtensions

REM Switch to script directory (portable across machines, no hardcoded path)
set "APP_DIR=%~dp0"
set "APP_ROOT=%APP_DIR:~0,-1%"
cd /d "%APP_DIR%"

REM Auto-configure PYTHONPATH (include local .pip-packages if present)
if exist "%APP_DIR%.pip-packages" (
    if defined PYTHONPATH (
        set "PYTHONPATH=%APP_ROOT%;%APP_DIR%.pip-packages;%PYTHONPATH%"
    ) else (
        set "PYTHONPATH=%APP_ROOT%;%APP_DIR%.pip-packages"
    )
) else (
    if defined PYTHONPATH (
        set "PYTHONPATH=%APP_ROOT%;%PYTHONPATH%"
    ) else (
        set "PYTHONPATH=%APP_ROOT%"
    )
)

REM Auto-detect Python 3 interpreter:
REM 1) PYTHON_EXE -> 2) F:\tools\Python311\python.exe -> 3) .venv -> 4) PATH(python) -> 5) py -3
set "PY_CMD="
set "PY_ARGS="

if defined PYTHON_EXE call :try_python "%PYTHON_EXE%"
if not defined PY_CMD if exist "F:\tools\Python311\python.exe" call :try_python "F:\tools\Python311\python.exe"
if not defined PY_CMD if exist "%APP_DIR%.venv\Scripts\python.exe" call :try_python "%APP_DIR%.venv\Scripts\python.exe"
if not defined PY_CMD (
    for /f "delims=" %%P in ('where python 2^>nul') do call :try_python "%%P"
)
if not defined PY_CMD (
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 --version >nul 2>&1
        if not errorlevel 1 (
            set "PY_CMD=py"
            set "PY_ARGS=-3"
        )
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3 interpreter not found. Please install Python 3.11+ or set PYTHON_EXE.
    exit /b 1
)

set "LOG_FILE=%APP_DIR%server_output.log"

REM Support --check or NIVO_START_DRY_RUN=1 to validate env detection without starting server
if /i "%~1"=="--check" goto :dry_run
if "%NIVO_START_DRY_RUN%"=="1" goto :dry_run

if defined PY_ARGS (
    "%PY_CMD%" %PY_ARGS% app.py > "%LOG_FILE%" 2>&1
) else (
    "%PY_CMD%" app.py > "%LOG_FILE%" 2>&1
)
exit /b %errorlevel%

:dry_run
echo APP_DIR=%APP_DIR%
echo PY_CMD=%PY_CMD%
echo PY_ARGS=%PY_ARGS%
echo PYTHONPATH=%PYTHONPATH%
echo LOG_FILE=%LOG_FILE%
exit /b 0

:try_python
if defined PY_CMD goto :eof
"%~1" --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=%~1"
goto :eof
