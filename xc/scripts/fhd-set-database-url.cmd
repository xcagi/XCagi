@echo off
REM Configure DATABASE_URL / VECTOR_DB_URL / PYTHONPATH for local CMD sessions.
REM ASCII-only; CRLF line endings; UTF-8 without BOM. Safe: call "%~dp0fhd-set-database-url.cmd"

if /i "%~1"=="--launch" goto :launch

pushd "%~dp0.."
set "FHD_ROOT=%CD%"
if "%FHD_ROOT:~-1%"=="\" set "FHD_ROOT=%FHD_ROOT:~0,-1%"
popd

set "XCAGI_ROOT=%FHD_ROOT%\XCAGI"
if not exist "%XCAGI_ROOT%\" set "XCAGI_ROOT="

if /i "%~1"=="--resolved" goto :probe_ports
if defined DATABASE_URL if defined VECTOR_DB_URL goto :probe_ports
if not exist "%FHD_ROOT%\.env" if not exist "%FHD_ROOT%\XCAGI\.env" goto :probe_ports
call :choose_python
set "_XCAGI_DB_ENV_READ="
set "_XCAGI_DB_DELAYED="
if "!"=="" set "_XCAGI_DB_DELAYED=--delayed"
for /f "delims=" %%V in ('""%project_python%" "%FHD_ROOT%\scripts\launchers\windows_database_env.py" parent-cmd %_XCAGI_DB_DELAYED%"') do set "%%V"
set "project_python="
set "_XCAGI_DB_DELAYED="
if not defined _XCAGI_DB_ENV_READ exit /b 1
set "_XCAGI_DB_ENV_READ="

:probe_ports
set "PG5433_UP=0"
set "PG5432_UP=0"
powershell -NoProfile -Command "$c=New-Object Net.Sockets.TcpClient; try{$c.Connect('127.0.0.1',5433); exit 0} catch {exit 1} finally{$c.Dispose()}" >nul 2>&1
if not errorlevel 1 set "PG5433_UP=1"
powershell -NoProfile -Command "$c=New-Object Net.Sockets.TcpClient; try{$c.Connect('127.0.0.1',5432); exit 0} catch {exit 1} finally{$c.Dispose()}" >nul 2>&1
if not errorlevel 1 set "PG5432_UP=1"

set "PG_PORT=5433"
if "%PG5433_UP%"=="0" if "%PG5432_UP%"=="1" set "PG_PORT=5432"
if not defined DATABASE_URL set "DATABASE_URL=postgresql+psycopg://xcagi:xcagi@127.0.0.1:%PG_PORT%/xcagi"

REM 治根注：FHD_ROOT 必须放在 PYTHONPATH 第一位，XCAGI 在后（或不放）。
REM 历史上反过来会让 XCAGI/resources/、XCAGI/scripts/ 下的僵尸副本永远赢
REM FHD 主版本（namespace package 先到先得），典型症状是 /api/system/industries
REM 拿到 4-14 旧 industry_config，前端下拉出现 4 项 YAML 硬编码幽灵。
if exist "%FHD_ROOT%\XCAGI\app\" (
  if not defined PYTHONPATH (
    set "PYTHONPATH=%FHD_ROOT%;%FHD_ROOT%\XCAGI"
  ) else (
    echo ";%PYTHONPATH%;" | findstr /i /c:";%FHD_ROOT%;" >nul
    if errorlevel 1 set "PYTHONPATH=%FHD_ROOT%;%FHD_ROOT%\XCAGI;%PYTHONPATH%"
  )
) else (
  if not defined PYTHONPATH set "PYTHONPATH=%FHD_ROOT%"
)

set "FHD_REPO_ROOT=%FHD_ROOT%"
set "PG5433_UP="
set "PG5432_UP="
set "PG_PORT="
exit /b 0

:launch
setlocal DisableDelayedExpansion
for %%R in ("%~dp0..") do set "FHD_ROOT=%%~fR"
call :choose_python "%~2"
"%project_python%" "%FHD_ROOT%\scripts\launchers\windows_database_env.py" "%~2"
exit /b %errorlevel%

:choose_python
set "project_python=python"
if exist "%FHD_ROOT%\.venv\Scripts\python.exe" set "project_python=%FHD_ROOT%\.venv\Scripts\python.exe"
if /i "%~1"=="xcagi-backend.cmd" (
  if exist "%FHD_ROOT%\XCAGI\.venv\Scripts\python.exe" set "project_python=%FHD_ROOT%\XCAGI\.venv\Scripts\python.exe"
) else if not exist "%FHD_ROOT%\.venv\Scripts\python.exe" (
  if exist "%FHD_ROOT%\XCAGI\.venv\Scripts\python.exe" set "project_python=%FHD_ROOT%\XCAGI\.venv\Scripts\python.exe"
)
exit /b 0
