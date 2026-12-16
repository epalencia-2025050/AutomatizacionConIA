param([string]$Cuenta = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
$python = (Resolve-Path (Join-Path $root ".venv\Scripts\python.exe")).Path
if (!(Test-Path (Join-Path $root "config\empresas.yaml"))) { throw "Falta configurar las empresas" }
$action = New-ScheduledTaskAction -Execute $python -Argument "-m src.agent tick" -WorkingDirectory $root
$start = [datetime]::Today.AddMinutes(15 * (1 + [math]::Floor((Get-Date).TimeOfDay.TotalMinutes / 15)))
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 4)
if (Get-ScheduledTask -TaskName "FEL-Agente" -ErrorAction SilentlyContinue) { throw "La tarea ya existe" }
$cred = Get-Credential -UserName $Cuenta -Message "Cuenta de Windows que guarda las claves del agente FEL. Usa la contrasena de Windows, no el PIN."
if (!$cred) { throw "Registro cancelado" }
$login = [System.Security.Principal.NTAccount]::new($cred.UserName)
if ($login.Translate([System.Security.Principal.SecurityIdentifier]).Value -ne [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value -or $Cuenta -ne [System.Security.Principal.WindowsIdentity]::GetCurrent().Name) {
    throw "Se necesita la misma cuenta que guarda las claves"
}
Register-ScheduledTask -TaskName "FEL-Agente" -Trigger $trigger -Action $action -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited
