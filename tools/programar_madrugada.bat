@echo off
REM ======================================================================
REM Programa la ejecución automática diaria en la madrugada (03:00 AM)
REM leyendo el buzón de correo de facturas (--desde-correo --headless).
REM ======================================================================
setlocal

set "TASK_NAME=AutomatizacionDTE_Madrugada"
set "PROJECT_DIR=%~dp0.."
for %%I in ("%PROJECT_DIR%") do set "PROJECT_DIR=%%~fI"

if exist "%PROJECT_DIR%\venv\Scripts\python.exe" (
    set "PY_EXE=%PROJECT_DIR%\venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)

set "CMD=\"%PY_EXE%\" \"%PROJECT_DIR%\main.py\" --desde-correo --headless"

echo Creando tarea programada "%TASK_NAME%" (diaria a las 03:00)...
schtasks /Create /F /SC DAILY /ST 03:00 /TN "%TASK_NAME%" /TR %CMD%
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] No se pudo crear la tarea. Ejecuta esta consola como Administrador.
    exit /b 1
)

echo [OK] Tarea "%TASK_NAME%" programada exitosamente para ejecutarse cada madrugada a las 03:00.
echo Para desprogramarla: schtasks /Delete /TN "%TASK_NAME%" /F
endlocal
