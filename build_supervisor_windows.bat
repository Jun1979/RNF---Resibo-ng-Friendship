@echo off
rem  Builds the small Rust supervisor (bin\rnf-supervisor.exe). run_windows.bat uses it when it exists.
rem  Needs Rust (https://rustup.rs). Without Rust, download the ready-made exe from the GitHub Actions run
rem  "rnf-supervisor" (artifact rnf-supervisor-windows) and put it in the bin folder.
cd /d "%~dp0"
where cargo >nul 2>nul
if errorlevel 1 (
  echo Rust is not installed. Install it from rustup.rs, or use the exe from GitHub Actions.
  pause
  exit /b 1
)
cargo build --release --manifest-path rust\rnf-supervisor\Cargo.toml
if errorlevel 1 (
  echo Build failed. Kung may error sa itaas, i-screenshot.
  pause
  exit /b 1
)
if not exist bin mkdir bin
copy /y rust\rnf-supervisor\target\release\rnf-supervisor.exe bin\rnf-supervisor.exe
echo.
echo Done: bin\rnf-supervisor.exe  (run_windows.bat will use it from now on; delete the file to go back to the Python supervisor)
pause
