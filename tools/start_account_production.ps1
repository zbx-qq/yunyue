param([int]$StartRow = 213)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$configuration = Join-Path $env:LOCALAPPDATA 'Yunyue\deployment\account-queue.json'
$python = Join-Path $projectRoot '.venv-webhook\Scripts\pythonw.exe'
$directory = Join-Path $projectRoot 'work\account_queue'
if ($StartRow -lt 2 -or -not (Test-Path -LiteralPath $configuration) -or -not (Test-Path -LiteralPath $python)) {
    throw 'Account production configuration or runtime is missing.'
}
New-Item -ItemType Directory -Path $directory -Force | Out-Null
$stopFile = Join-Path $directory 'production.stop'
if (Test-Path -LiteralPath $stopFile) { Remove-Item -LiteralPath $stopFile }
$arguments = '-X utf8 -B -u -m task_queue.account_supervisor --config "{0}" --start-row {1}' -f $configuration, $StartRow
$existingTask = Get-ScheduledTask -TaskName 'YunyueAccountProduction' -ErrorAction SilentlyContinue
if ($existingTask -and ($existingTask.Actions | Where-Object { $_.Arguments -notmatch 'task_queue\.account_supervisor' })) {
    throw 'A different scheduled task already owns the production task name.'
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'YunyueAccountProduction' -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Description 'Authorized account queue, actual sheet row 213 onward; original stores and profile checkpoints.' -Force | Out-Null
Start-ScheduledTask -TaskName 'YunyueAccountProduction'
Write-Output ('Account production supervisor requested; start row {0}; logs: {1}' -f $StartRow, $directory)
