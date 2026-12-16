$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
if (!(Test-Path .\.venv\Scripts\python.exe)) {
    python -m venv .venv
    if ($LASTEXITCODE) { throw "Error al crear el entorno" }
}
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw "Error de dependencias" }
& $python -m playwright install chromium
if ($LASTEXITCODE) { throw "Error al instalar Chromium" }
& $python -m pytest -q
if ($LASTEXITCODE) { throw "Revisar las pruebas" }
Write-Output "Entorno preparado. Consulta MANUAL_FEL.md antes de configurar la empresa."
