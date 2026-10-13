param([switch]$Watch)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$deploymentDirectory = Join-Path $env:LOCALAPPDATA 'Yunyue\deployment'
$settingsPath = Join-Path $deploymentDirectory 'settings.json'
$stateDirectory = Join-Path $projectRoot 'work\deployment'
$statePath = Join-Path $stateDirectory 'runtime.json'
New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null
$pythonPath = Join-Path $projectRoot '.venv-webhook\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$initialSettings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($initialSettings.services_enabled -eq $false) {
    Write-Output 'All local production services are paused.'
    exit 0
}
$serviceState = @{}
if (Test-Path -LiteralPath $statePath) {
    $oldState = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($property in $oldState.PSObject.Properties) { $serviceState[$property.Name] = $property.Value }
}
function Save-ServiceState {
    $serviceState | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
}
function Ensure-PythonService($name, $entry, $arguments) {
    if ($serviceState.ContainsKey($name)) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $($serviceState[$name])" -ErrorAction SilentlyContinue
        if ($existing -and $existing.CommandLine.Contains($entry)) { return }
    }
    $started = Start-Process -FilePath $pythonPath -ArgumentList ('-X utf8 ' + $arguments) `
        -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $stateDirectory ($name + '-stdout.log')) `
        -RedirectStandardError (Join-Path $stateDirectory ($name + '-stderr.log'))
    $serviceState[$name] = $started.Id
    Save-ServiceState
    Start-Sleep -Seconds 2
    $started.Refresh()
    if ($started.HasExited) { throw ($name + ' failed to start; inspect local service logs.') }
}
function Ensure-Services {
    $settings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($settings.services_enabled -eq $false) { return }
    if (-not (Test-Path -LiteralPath $settings.approval_database)) { throw 'Approval database is missing.' }
    $databaseArguments = '--approval-database "{0}" --binding-database "{1}" --check-database "{2}" --config-dir "{3}"' -f `
        $settings.approval_database, $settings.binding_database, $settings.check_database, $settings.config_directory
    $billingArguments = '-m billing.server --port 8002 ' + $databaseArguments
    if ($settings.billing_callback_config) {
        $billingArguments += ' --callback-config "{0}"' -f $settings.billing_callback_config
    }
    Ensure-PythonService 'billing' '-m billing.server' $billingArguments
    $workerProgram = Join-Path $projectRoot 'tools\deployed_worker.py'
    if ($settings.approval_worker_enabled -ne $false) {
        Ensure-PythonService 'approval' 'deployed_worker.py' ('"{0}" --db-file "{1}"' -f $workerProgram, $settings.approval_database)
    }
    $gatewayArguments = '-m task_queue.gateway --port 80 ' + $databaseArguments
    if ($settings.approval_upstream) {
        $relay = $settings.invitation_ssh
        if (-not $relay) { throw 'Invitation SSH relay configuration is missing.' }
        $relayEntry = '127.0.0.1:{0}:127.0.0.1:{1}' -f $relay.local_port, $relay.remote_port
        $existingRelay = $null
        if ($serviceState.ContainsKey('invitation_ssh')) {
            $existingRelay = Get-CimInstance Win32_Process -Filter "ProcessId = $($serviceState['invitation_ssh'])" -ErrorAction SilentlyContinue
        }
        if (-not ($existingRelay -and $existingRelay.ExecutablePath -eq $relay.executable -and
                  $existingRelay.CommandLine.Contains($relayEntry) -and $existingRelay.CommandLine.Contains($relay.key_file))) {
            $relayArguments = '-N -T -i "{0}" -L {1} -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile={2}" {3}' -f `
                $relay.key_file, $relayEntry, $relay.known_hosts, $relay.destination
            $relayProcess = Start-Process -FilePath $relay.executable -ArgumentList $relayArguments -WindowStyle Hidden -PassThru `
                -RedirectStandardOutput (Join-Path $stateDirectory 'invitation-ssh-stdout.log') `
                -RedirectStandardError (Join-Path $stateDirectory 'invitation-ssh-stderr.log')
            $serviceState['invitation_ssh'] = $relayProcess.Id
            Save-ServiceState
            Start-Sleep -Seconds 2
            $relayProcess.Refresh()
            if ($relayProcess.HasExited) { throw 'Invitation SSH relay failed to start.' }
        }
        $gatewayArguments += ' --approval-upstream "{0}"' -f $settings.approval_upstream
    }
    Ensure-PythonService 'gateway' '-m task_queue.gateway' $gatewayArguments
    $existingTunnel = Get-CimInstance Win32_Process | Where-Object {
        $_.ExecutablePath -eq $settings.tunnel_executable -and $_.CommandLine -match '20242'
    } | Select-Object -First 1
    if ($existingTunnel) {
        $serviceState['cloudflare'] = $existingTunnel.ProcessId
    } else {
        $tunnelArguments = 'tunnel --protocol quic --no-autoupdate --metrics 127.0.0.1:20242 run --token-file "{0}"' -f $settings.tunnel_token_file
        $tunnel = Start-Process -FilePath $settings.tunnel_executable -ArgumentList $tunnelArguments `
            -WorkingDirectory $stateDirectory -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $stateDirectory 'cloudflare-stdout.log') `
            -RedirectStandardError (Join-Path $stateDirectory 'cloudflare-stderr.log')
        $serviceState['cloudflare'] = $tunnel.Id
        Start-Sleep -Seconds 2
        $tunnel.Refresh()
        if ($tunnel.HasExited) { throw 'Cloudflare tunnel failed to start.' }
    }
    Save-ServiceState
}
if ($Watch) {
    $watchMutex = New-Object System.Threading.Mutex($false, 'Local\YunyueServiceSupervisor')
    if (-not $watchMutex.WaitOne(0)) { exit 0 }
    try {
        do {
            try { Ensure-Services }
            catch { Add-Content -LiteralPath (Join-Path $stateDirectory 'supervisor.log') -Value ((Get-Date -Format o) + ' Service startup failed; inspect local logs.') }
            Start-Sleep -Seconds 5
        } while ($true)
    } finally { $watchMutex.ReleaseMutex(); $watchMutex.Dispose() }
} else {
    $manualMutex = New-Object System.Threading.Mutex($false, 'Local\YunyueServiceSupervisor')
    if (-not $manualMutex.WaitOne(0)) {
        Write-Output 'Services are already managed by the background supervisor.'
        exit 0
    }
    try {
        Ensure-Services
        Write-Output 'Configured gateway, consumers and tunnel are running.'
    } finally { $manualMutex.ReleaseMutex(); $manualMutex.Dispose() }
}
