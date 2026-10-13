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
function Save-InvitationState {
    $serviceState | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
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
    Save-InvitationState
    Start-Sleep -Seconds 2
    $started.Refresh()
    if ($started.HasExited) { throw 'Invitation process failed to start; inspect local logs.' }
}
function Ensure-InvitationTunnel($settings) {
    if ($settings.tunnel_enabled -ne $true) { return }
    if (-not (Test-Path -LiteralPath $settings.tunnel_executable) -or
        -not (Test-Path -LiteralPath $settings.tunnel_token_file)) { throw 'Tunnel deployment files are missing.' }
    $existing = $null
    if ($serviceState.ContainsKey('cloudflare')) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $($serviceState['cloudflare'])" -ErrorAction SilentlyContinue
    }
    if ($existing -and $existing.ExecutablePath -eq $settings.tunnel_executable -and
        $existing.CommandLine.Contains($settings.tunnel_token_file) -and $existing.CommandLine.Contains('20242')) { return }
    $arguments = 'tunnel --protocol quic --no-autoupdate --metrics 127.0.0.1:20242 run --token-file "{0}"' -f $settings.tunnel_token_file
    $started = Start-Process -FilePath $settings.tunnel_executable -ArgumentList $arguments `
        -WorkingDirectory $stateDirectory -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $stateDirectory 'cloudflare-stdout.log') `
        -RedirectStandardError (Join-Path $stateDirectory 'cloudflare-stderr.log')
    $serviceState['cloudflare'] = $started.Id
    Save-InvitationState
    Start-Sleep -Seconds 2
    $started.Refresh()
    if ($started.HasExited) { throw 'Invitation tunnel failed to start; inspect local logs.' }
}
function Ensure-InvitationServices {
    $settings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not (Test-Path -LiteralPath $settings.database)) { throw 'Invitation database is missing.' }
    $webhookPort = 8000
    if ($null -ne $settings.webhook_port) { $webhookPort = [int]$settings.webhook_port }
    if ($webhookPort -lt 1 -or $webhookPort -gt 65535) { throw 'Invalid invitation webhook port.' }
    Ensure-InvitationProcess 'webhook' '-m task_queue.webhook' ('-m task_queue.webhook --port {0} --config-dir "{1}" --db-file "{2}"' -f $webhookPort, $settings.config_directory, $settings.database)
    if ($settings.consumer_enabled -eq $true) {
        Ensure-InvitationProcess 'approval' 'deployed_worker.py' ('"{0}" --db-file "{1}"' -f (Join-Path $projectRoot 'tools\deployed_worker.py'), $settings.database)
    }
    Ensure-InvitationTunnel $settings
    if ($settings.monitor_enabled -eq $true) {
        Ensure-InvitationProcess 'monitor' '-m task_queue.monitor' ('-m task_queue.monitor --port 8765 --config-dir "{0}" --db-file "{1}" --runtime-dir "{2}"' -f $settings.config_directory, $settings.database, $stateDirectory)
    }
}
$watchMutex = New-Object System.Threading.Mutex($false, 'Local\YunyueInvitationSupervisor')
if (-not $watchMutex.WaitOne(0)) { exit 0 }
try {
    do {
        $cycleOk = $false
        try { Ensure-InvitationServices; $cycleOk = $true }
        catch {
            Add-Content -LiteralPath (Join-Path $stateDirectory 'invitation-supervisor.log') -Value ((Get-Date -Format o) + ' Startup failed; inspect local service logs.')
            if (-not $Watch) { throw }
        }
        [PSCustomObject]@{at=[DateTime]::UtcNow.ToString('o');cycle_ok=$cycleOk;pid=$PID} | ConvertTo-Json | Set-Content (Join-Path $stateDirectory 'invitation-heartbeat.json') -Encoding UTF8
        if ($Watch) { Start-Sleep -Seconds 5 }
    } while ($Watch)
} finally { $watchMutex.ReleaseMutex(); $watchMutex.Dispose() }
