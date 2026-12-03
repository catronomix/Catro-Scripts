@echo off
setlocal disabledelayedexpansion

:: Force UTF-8 for the child Python process. Without this, piped or redirected
:: output falls back to the console code page (cp1252) and the table comes out
:: as mojibake or a UnicodeEncodeError.
set "PYTHONUTF8=1"

:: Define ANSI escape code for colors
for /F "tokens=1,2 delims=#" %%a in ('"prompt #$H#$E# & echo on & for %%b in (1) do rem"') do set "ESC=%%b"

set "C_RESET=%ESC%[0m"
set "C_HEADER=%ESC%[95m"
set "C_CYAN=%ESC%[96m"
set "C_YELLOW=%ESC%[93m"
set "C_GREEN=%ESC%[92m"
set "C_RED=%ESC%[91m"
set "C_BOLD=%ESC%[1m"

:: Get the directory where this batch file is located
set "SCRIPT_DIR=%~dp0"

:: Resolve the Python interpreter once instead of assuming "python" exists.
:: Prefer "python", then fall back to the "py" launcher. PY_CMD is reused for
:: every Python call below so both call sites stay in sync.
::
:: Detect by running the candidate, not by asking "where": where.exe lives in
:: C:\Windows\System32, so a host whose PATH omits System32 makes the lookup
:: fail silently even though "python" itself resolves and runs fine. A probe
:: also rejects a Windows Store stub that exits non-zero without a real Python.
set "PY_CMD="
python -c "import sys" >nul 2>nul && set "PY_CMD=python"
if not defined PY_CMD py -3 -c "import sys" >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    echo %C_RED%Error: no Python interpreter found. Install Python 3.11+ and make sure either "python" or "py" is on your PATH.%C_RESET%
    exit /b 9009
)

:: Put the checkout on PYTHONPATH so scripts and the launcher resolve `tui` and
:: `utils` from any working directory.
if defined PYTHONPATH (
    set "PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%SCRIPT_DIR%"
)

:: No argument: the fullscreen TUI is the default. A leading "-" is a launcher
:: flag (-i / --interactive), not a script name.
::
:: These two cases jump to a top-level label instead of calling inside the
:: parenthesised block: `%errorlevel%` there would be expanded when the block is
:: parsed, before the child runs, so the child's exit code would be lost.
if "%~1"=="" goto :run_launcher
set "FIRST_ARG=%~1"
if "%FIRST_ARG:~0,1%"=="-" goto :run_launcher

:: Check for action shorthand '.' to invoke the action script with a 'run' command.
if not "%~1"=="." goto :not_dot
set "MODE=action"
shift
goto :collect

:not_dot
set "MODE=script"
set "SCRIPT_NAME=%~1"
set "FULL_PATH=%SCRIPT_DIR%scripts\%SCRIPT_NAME%\__main__.py"

:: Check if the script package exists
if not exist "%FULL_PATH%" (
    echo %C_RED%Error: Script "%SCRIPT_NAME%" not found in %SCRIPT_DIR%scripts%C_RESET%
    exit /b 1
)

:: Shift off the script name so only the script's own arguments remain
shift


:: ---------------------------------------------------------------------------
:: Collect every remaining argument, re-quoting each token exactly once.
:: This survives more than 9 arguments and stops cmd metacharacters
:: (& | ( ) ) inside an argument from splitting the command.
::
:: Delayed expansion is deliberately left off, so the unquoted `set` form is
:: required here: wrapping the whole value in quotes (set "ARGS=%ARGS% "%~1"")
:: would close the quoting early once ARGS already holds a quoted metachar
:: argument, and the next token's & would split the line.
::
:: `if "%~1"==""` terminates the loop. An argument that is itself empty is
:: therefore not passed through; that is an accepted limitation.
:: ---------------------------------------------------------------------------
:collect
set ARGS=
:collect_loop
if "%~1"=="" goto :collected
set ARGS=%ARGS% "%~1"
shift
goto :collect_loop

:collected
if "%MODE%"=="action" goto :run_action

:: Run the python script with all remaining arguments
%PY_CMD% "%FULL_PATH%" %ARGS%
exit /b %errorlevel%

:run_action
%PY_CMD% "%SCRIPT_DIR%scripts\action\__main__.py" run %ARGS%
exit /b %errorlevel%

:: No script name, or a launcher flag: hand the whole argument list to the
:: Python launcher. Reached only by goto, so this exit is top-level and its
:: `%errorlevel%` is the child's real code.
:run_launcher
%PY_CMD% -m program %*
exit /b %errorlevel%