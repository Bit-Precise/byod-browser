@echo off
setlocal
rem Run after DEPS sync and hooks, with an independent Chromium 160 checkout.
if "%~1"=="" goto usage
if /i not "%~2"=="prepare" if /i not "%~2"=="build" goto usage
set "TOOLS=%~dp0"
set "DEPOT_TOOLS_UPDATE=0"
set "DEPOT_TOOLS_WIN_TOOLCHAIN=0"
set "OUT=out\Grips"
if not defined BYOD_NINJA_JOBS set "BYOD_NINJA_JOBS=8"
call python3 -c "import os, sys; n = os.environ['BYOD_NINJA_JOBS']; sys.exit(0 if n.isascii() and n.isdecimal() and int(n) > 0 else 1)"
if errorlevel 1 (
  echo BYOD_NINJA_JOBS must be a positive integer.
  exit /b 2
)
cd /d "%~1" || exit /b 2
call python3 "%TOOLS%verify-chromium-source.py" --root . --replay
if errorlevel 1 exit /b 3
if not exist third_party\ninja\ninja.exe (
  echo Run gclient sync and gclient runhooks first.
  exit /b 4
)
if not exist "%OUT%" mkdir "%OUT%" || exit /b 5
if exist "%OUT%\args.gn" (
  fc /b "%OUT%\args.gn" "%TOOLS%chromium-160-args.gn" >nul
  if errorlevel 1 (
    echo Existing GN arguments differ. Use a separate checkout for Chromium 160.
    exit /b 6
  )
) else (
  if exist "%OUT%\build.ninja" exit /b 6
  copy "%TOOLS%chromium-160-args.gn" "%OUT%\args.gn" >nul || exit /b 6
)
set "BACKUP=%OUT%\byod-backup-%RANDOM%-%RANDOM%"
mkdir "%BACKUP%" || exit /b 7
for %%F in (args.gn .ninja_log .ninja_deps byod-build-manifest.json) do (
  if exist "%OUT%\%%F" (
    copy "%OUT%\%%F" "%BACKUP%\%%F" >nul || exit /b 7
  )
)
call gn gen "%OUT%" --fail-on-unused-args
if errorlevel 1 exit /b 8
rem Resolve a stale generator stamp before the dry run so it sees the full graph.
third_party\ninja\ninja.exe -C "%OUT%" build.ninja
if errorlevel 1 exit /b 8
third_party\ninja\ninja.exe -C "%OUT%" -n chrome > "%BACKUP%\dry-run.log" 2>&1
if errorlevel 1 (
  type "%BACKUP%\dry-run.log"
  exit /b 9
)
echo Ninja dry run saved in %BACKUP%\dry-run.log
call python3 -c "from pathlib import Path; print(Path(r'%BACKUP%\dry-run.log').read_text(errors='replace').splitlines()[-1])"
if /i "%~2"=="prepare" exit /b 0
if exist "%OUT%\byod-build-manifest.json" (
  move "%OUT%\byod-build-manifest.json" "%BACKUP%\before-build.json" >nul || exit /b 10
)
third_party\ninja\ninja.exe -C "%OUT%" -j%BYOD_NINJA_JOBS% -k 10 chrome
if errorlevel 1 exit /b 11
if not exist "%OUT%\chrome_renderer.dll" (
  echo Chromium 160 requires chrome_renderer.dll for this build configuration.
  exit /b 11
)
call python3 "%TOOLS%verify-chromium-source.py" --root .
if errorlevel 1 exit /b 12
call python3 "%TOOLS%..\grips_build_manifest.py" write --root . --out "%OUT%"
if errorlevel 1 exit /b 13
call python3 "%TOOLS%..\grips_build_manifest.py" verify --root . --out "%OUT%"
if errorlevel 1 exit /b 14
call python3 "%TOOLS%verify-byod-user-agent.py" --chrome "%OUT%\chrome.exe" --version 160.0.8195.45 --headless
exit /b %errorlevel%

:usage
echo Usage: %~nx0 ^<Chromium src directory^> prepare^|build
exit /b 1
