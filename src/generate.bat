@echo off
REM Starts the step-by-step generator. With arguments, runs the engine:
REM generate.bat C:\path\to\stock.dtb [OPTIONS] [-o output.dtbo]
where py >nul 2>nul
if not errorlevel 1 (
  py -3 "%~dp0archr_dtbo_tui.py" %*
  exit /b
)
where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Use the ready-made program instead, no Python needed:
  echo https://arch-r.io/overlay-generator/
  pause
  exit /b 1
)
python "%~dp0archr_dtbo_tui.py" %*
