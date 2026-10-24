param(
    [Parameter(Mandatory=$true)][ValidateSet('coordinator','node')][string]$Role,
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Config,
    [Parameter(Mandatory=$true)][string]$Log,
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot)
)
$ErrorActionPreference = 'Stop'
foreach ($target in @($Python,$Config)) {
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Cluster runtime/configuration is missing.' }
}
$name = if ($Role -eq 'coordinator') {'YunyueAccountCluster'} else {'YunyueAccountClusterNode'}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$arguments = '-X utf8 -B -u -m task_queue.account_cluster_launcher --role {0} --config "{1}" --log "{2}"' -f $Role,$Config,$Log
$action = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'Account cluster dashboard/node infrastructure. Production starts only from authorized dashboard scope.' -Force | Out-Null
Start-ScheduledTask -TaskName $name
Write-Output ('Cluster infrastructure task requested: ' + $name)
