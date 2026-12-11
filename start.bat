@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "EARLYGO_START_MESSAGES=%~dp0web\start-messages.json"
pushd "%~dp0" || goto :no_directory
if "%~1"=="--launch-services" goto :launch_services

if not exist ".venv\Scripts\activate.bat" (
    call :message missing_venv
    goto :failed
)
call ".venv\Scripts\activate.bat" || goto :failed

python -X utf8 web\restart_ports.py || goto :failed

call :message ready
start "" "http://localhost:8501/" || call :message browser_failed
call :message stop_hint
call :message close_launcher_hint
pause >nul
popd
exit /b 0

:launch_services
call :message start_api
start "Reverse Trip - FastAPI" "%ComSpec%" /d /c "python -m uvicorn api:app --host localhost --port 8000" || goto :service_failed
call :wait_for_200 http://localhost:8000/health || goto :service_failed

call :message start_web
set "PLAN_API_URL=http://localhost:8000"
start "Reverse Trip - Streamlit" "%ComSpec%" /d /c "python -m web.run_streamlit run web/app.py --server.headless true --server.address localhost --server.port 8501" || goto :service_failed
call :wait_for_200 http://localhost:8501/_stcore/health || goto :service_failed

popd
exit /b 0

:service_failed
call :message service_failed
popd
exit /b 1

:failed
pause
popd
exit /b 1

:no_directory
call :message no_directory
pause
exit /b 1

:message
powershell.exe -NoProfile -Command ^
    "$messages = Get-Content -Raw -Encoding UTF8 -LiteralPath $env:EARLYGO_START_MESSAGES | ConvertFrom-Json; Write-Host $messages.'%~1'"
exit /b %errorlevel%

:wait_for_200
powershell.exe -NoProfile -Command ^
    "$deadline = [DateTime]::UtcNow.AddSeconds(30);" ^
    "while ([DateTime]::UtcNow -lt $deadline) {" ^
    "    $status = curl.exe --noproxy '*' --silent --max-time 1 --output NUL --write-out '%%{http_code}' '%~1';" ^
    "    if ($status -eq '200') { exit 0 }; Start-Sleep -Milliseconds 350" ^
    "}; exit 1"
exit /b %errorlevel%
