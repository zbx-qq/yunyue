param([switch]$Watch)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$deploymentDirectory = Join-Path $env:LOCALAPPDATA 'Yunyue\deployment'
$settingsPath = Join-Path $deploymentDirectory 'invitation-settings.json'
$stateDirectory = Join-Path $projectRoot 'work\deployment'
$statePath = Join-Path $stateDirectory 'invitation-runtime.json'
New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null
$pythonPath = Join-Path $projectRoot '.venv-webhook\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$serviceState = @{}
if (Test-Path -LiteralPath $statePath) {
    $oldState = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($property in $oldState.PSObject.Properties) { $serviceState[$property.Name] = $property.Value }
}
function Ensure-InvitationProcess($name, $entry, $arguments) {
    if ($serviceState.ContainsKey($name)) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $($serviceState[$name])" -ErrorAction SilentlyContinue
        if ($existing -and $existing.CommandLine.Contains($entry)) { return }
    }
    $started = Start-Process -FilePath $pythonPath -ArgumentList ('-X utf8 ' + $arguments) `
        -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $stateDirectory ($name + '-stdout.log')) `
        -RedirectStandardError (Join-Path $stateDirectory ($name + '-stderr.log'))
    $serviceState[$name] = $started.Id
    $serviceState | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
    Start-Sleep -Seconds 2
    $started.Refresh()
    if ($started.HasExited) { throw 'Invitation process failed to start; inspect local logs.' }
}
function Ensure-InvitationServices {
    $settings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not (Test-Path -LiteralPath $settings.database)) { throw 'Invitation database is missing.' }
    Ensure-InvitationProcess 'webhook' '-m task_queue.webhook' ('-m task_queue.webhook --port 8000 --config-dir "{0}" --db-file "{1}"' -f $settings.config_directory, $settings.database)
    if ($settings.consumer_enabled -eq $true) {
        Ensure-InvitationProcess 'approval' 'deployed_worker.py' ('"{0}" --db-file "{1}"' -f (Join-Path $projectRoot 'tools\deployed_worker.py'), $settings.database)
    }
}
$watchMutex = New-Object System.Threading.Mutex($false, 'Local\YunyueInvitationSupervisor')
if (-not $watchMutex.WaitOne(0)) { exit 0 }
try {
    do {
        try { Ensure-InvitationServices }
        catch {
            Add-Content -LiteralPath (Join-Path $stateDirectory 'invitation-supervisor.log') -Value ((Get-Date -Format o) + ' Startup failed; inspect local service logs.')
            if (-not $Watch) { throw }
        }
        if ($Watch) { Start-Sleep -Seconds 5 }
    } while ($Watch)
} finally { $watchMutex.ReleaseMutex(); $watchMutex.Dispose() }
