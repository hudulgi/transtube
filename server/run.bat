@echo off
REM One-command backend launcher (Windows). First run sets up the venv, installs
REM dependencies, and fetches a local deno.exe (no winget/PowerShell/admin needed).
REM Later runs skip straight to starting the server.
REM   run.bat
REM   set WHISPER_MODEL=medium && set PORT=8001 && run.bat
REM To reinstall deps after editing requirements.txt: delete .venv\.deps.ok
cd /d "%~dp0"

set "VENV=.venv"
set "PY=%VENV%\Scripts\python.exe"
if not defined WHISPER_MODEL set "WHISPER_MODEL=small"
if not defined PORT set "PORT=8000"

REM --- 1. venv ---
if not exist "%VENV%\" (
  echo [transtube] creating venv...
  python -m venv "%VENV%"
  if errorlevel 1 (
    echo [transtube] failed to create venv - is Python installed and on PATH?
    pause & exit /b 1
  )
)

REM --- 2. dependencies ---
if not exist "%VENV%\.deps.ok" (
  echo [transtube] installing dependencies ^(first run, may take a while^)...
  "%PY%" -m pip install --upgrade pip
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 ( echo [transtube] dependency install failed. & pause & exit /b 1 )
  type nul > "%VENV%\.deps.ok"
)

REM --- 3. deno (single exe; needed for look-ahead extraction) ---
where deno >nul 2>nul
if not errorlevel 1 (
  echo [transtube] deno found on PATH
  goto deno_done
)
if exist "%~dp0bin\deno.exe" goto deno_local
echo [transtube] deno not found - downloading deno.exe ^(no admin needed^)...
if not exist "%~dp0bin" mkdir "%~dp0bin"
curl -L -o "%~dp0bin\deno.zip" https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip
if errorlevel 1 (
  echo [transtube] could not download deno automatically.
  echo             Manual: download deno.exe from https://github.com/denoland/deno/releases
  echo             and place it in:  %~dp0bin\deno.exe
  echo             ^(extraction will fall back to live STT until then^)
  goto deno_done
)
tar -xf "%~dp0bin\deno.zip" -C "%~dp0bin"
del "%~dp0bin\deno.zip" 2>nul
:deno_local
set "PATH=%~dp0bin;%PATH%"
echo [transtube] using local deno at bin\deno.exe
:deno_done

REM --- 4. .env ---
if not exist ".env" (
  copy /y .env.example .env >nul
  echo [transtube] created .env - open it and set DEEPL_API_KEY ^(empty = fake-translate mode^).
)

echo [transtube] starting on http://127.0.0.1:%PORT%  (WHISPER_MODEL=%WHISPER_MODEL%)
"%PY%" -m uvicorn main:app --host 127.0.0.1 --port %PORT%
