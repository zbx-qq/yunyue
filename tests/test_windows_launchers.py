"""Run Windows deployment launchers with isolated configuration and mocked processes."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell deployment')
class WindowsLauncherTests(unittest.TestCase):
    def run_launcher(self, name, settings, expected_code=0, setup='', after='', watch=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / 'tools'
            tools.mkdir()
            script = tools / name
            script.write_bytes((Path(__file__).resolve().parents[1] / 'tools' / name).read_bytes())
            deployment = root / 'user' / 'Yunyue' / 'deployment'
            deployment.mkdir(parents=True)
            database = root / 'messages.sqlite3'
            database.touch()
            executable = root / 'cloudflared.exe'
            executable.touch()
            token = root / 'token-fixture.txt'
            token.write_text('fixture-token')
            config = dict(database=str(database), config_directory=str(root / '配置'),
                          tunnel_executable=str(executable), tunnel_token_file=str(token), **settings)
            filename = 'settings.json' if name == 'start_services.ps1' else 'invitation-settings.json'
            (deployment / filename).write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
            runner = root / 'runner.ps1'
            runner.write_text(r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$env:LOCALAPPDATA = '__USER__'
$global:YunyueFixtureLaunches = New-Object 'System.Collections.Generic.List[object]'
function Start-Sleep { param($Seconds,$Milliseconds) }
function Get-CimInstance { param($ClassName,$Filter,$ErrorAction) }
function Start-Process {
    param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle,[switch]$PassThru,$RedirectStandardOutput,$RedirectStandardError)
    $global:YunyueFixtureLaunches.Add([PSCustomObject]@{FilePath=$FilePath;Arguments=$ArgumentList;WindowStyle=$WindowStyle})
    $process = [PSCustomObject]@{Id=(1000+$global:YunyueFixtureLaunches.Count);HasExited=$false}
    $process | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
    return $process
}
__SETUP__
. '__SCRIPT__' __WATCH__
__AFTER__
ConvertTo-Json -InputObject @($global:YunyueFixtureLaunches.ToArray()) -Compress
""".replace('__USER__', str(root / 'user')).replace('__SCRIPT__', str(script))
               .replace('__SETUP__', setup).replace('__AFTER__', after)
               .replace('__WATCH__', '-Watch' if watch else ''), encoding='utf-8-sig')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner)],
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=20)
            self.assertEqual(result.returncode, expected_code, result.stderr)
            lines = result.stdout.strip().splitlines()
            if lines and lines[-1].startswith('['):
                return json.loads(lines[-1]), result.stdout
            return [], result.stdout + result.stderr

    def test_direct_server_launches_local_port_80_worker_and_tunnel_hidden(self):
        launches, _ = self.run_launcher('start_invitation.ps1', dict(webhook_port=80, consumer_enabled=True, tunnel_enabled=True))
        self.assertEqual(len(launches), 3)
        self.assertIn('--port 80 ', launches[0]['Arguments'])
        self.assertIn('配置', launches[0]['Arguments'])
        self.assertIn('deployed_worker.py', launches[1]['Arguments'])
        self.assertIn('--token-file ', launches[2]['Arguments'])
        self.assertTrue(all(row['WindowStyle'] == 'Hidden' for row in launches))

    def test_default_port_and_disabled_tunnel_keep_prior_behavior(self):
        launches, _ = self.run_launcher('start_invitation.ps1', dict(consumer_enabled=False, tunnel_enabled=False))
        self.assertEqual(len(launches), 1)
        self.assertIn('--port 8000 ', launches[0]['Arguments'])

    def test_monitor_enabled_adds_separate_loopback_dashboard(self):
        launches, _ = self.run_launcher('start_invitation.ps1', dict(consumer_enabled=False, monitor_enabled=True))
        self.assertEqual(len(launches), 2)
        self.assertIn('-m task_queue.monitor --port 8765 ', launches[1]['Arguments'])
        self.assertIn('--runtime-dir ', launches[1]['Arguments'])

    def test_local_pause_starts_no_services_or_tunnel(self):
        launches, output = self.run_launcher('start_services.ps1', dict(services_enabled=False))
        self.assertEqual(launches, [])
        self.assertIn('All local production services are paused.', output)

    def test_invalid_port_launches_nothing(self):
        # An invalid port is rejected by the actual launcher before creating a process.
        launches, output = self.run_launcher('start_invitation.ps1', dict(webhook_port=70000, consumer_enabled=True), expected_code=1)
        self.assertEqual(launches, [])
        self.assertIn('Invalid invitation webhook port.', output)

    def test_locked_heartbeat_preserves_last_json_and_recovers_without_restart(self):
        after = r"""
$heartbeatPath = Join-Path $stateDirectory 'invitation-heartbeat.json'
$old = '{"at":"2000-01-01T00:00:00Z","cycle_ok":true,"pid":123}'
[System.IO.File]::WriteAllText($heartbeatPath, $old)
$global:FixtureRetries = 0
function Start-Sleep { param($Seconds,$Milliseconds) if($Milliseconds -eq 150){$global:FixtureRetries++} }
$locked = [System.IO.File]::Open($heartbeatPath, 'Open', 'Read', 'Read')
try {
    if(Save-InvitationHeartbeat $true){throw 'Locked heartbeat unexpectedly succeeded'}
    if([System.IO.File]::ReadAllText($heartbeatPath) -ne $old){throw 'Last good heartbeat changed'}
    if($global:FixtureRetries -ne 2){throw 'Heartbeat retries were not bounded'}
    if(@(Get-ChildItem $stateDirectory -Filter 'invitation-heartbeat.*.tmp').Count){throw 'Temporary heartbeat leaked'}
} finally { $locked.Dispose() }
if(-not (Save-InvitationHeartbeat $true)){throw 'Heartbeat did not recover'}
$saved = Get-Content $heartbeatPath -Raw | ConvertFrom-Json
if($saved.pid -ne $PID -or -not $saved.cycle_ok -or $saved.at -eq '2000-01-01T00:00:00Z'){throw 'Invalid recovered heartbeat'}
if(-not (Get-Content (Join-Path $stateDirectory 'invitation-supervisor.log') -Raw).Contains('Heartbeat update failed')){throw 'Failure not logged'}
Write-Output 'FIXTURE_HEARTBEAT_RECOVERED'
"""
        launches, output = self.run_launcher('start_invitation.ps1',
                                             dict(consumer_enabled=False), after=after)
        self.assertEqual(len(launches), 1)
        self.assertIn('FIXTURE_HEARTBEAT_RECOVERED', output)

    def test_watch_survives_locked_heartbeat_and_log_then_resumes_updates(self):
        setup = r"""
$fixtureState = Join-Path $PSScriptRoot 'work\deployment'
New-Item -ItemType Directory -Path $fixtureState -Force | Out-Null
$heartbeatPath = Join-Path $fixtureState 'invitation-heartbeat.json'
$logPath = Join-Path $fixtureState 'invitation-supervisor.log'
[System.IO.File]::WriteAllText($heartbeatPath, '{"at":"2000-01-01T00:00:00Z","cycle_ok":true,"pid":123}')
[System.IO.File]::WriteAllText($logPath, '')
$global:FixtureHeartbeatLock = [System.IO.File]::Open($heartbeatPath, 'Open', 'Read', 'Read')
$global:FixtureLogLock = [System.IO.File]::Open($logPath, 'Open', 'Read', 'Read')
$global:FixtureCycles = 0
function Start-Sleep {
    param($Seconds,$Milliseconds)
    if($Seconds -eq 5){
        $global:FixtureCycles++
        if($global:FixtureCycles -eq 2){
            $global:FixtureHeartbeatLock.Dispose()
            $global:FixtureLogLock.Dispose()
        }
        if($global:FixtureCycles -eq 3){$script:Watch=$false}
    }
}
"""
        after = r"""
if($global:FixtureCycles -ne 3){throw 'Watch stopped before recovery'}
$saved = Get-Content (Join-Path $stateDirectory 'invitation-heartbeat.json') -Raw | ConvertFrom-Json
if($saved.pid -ne $PID -or -not $saved.cycle_ok){throw 'Watch did not resume heartbeat'}
Write-Output 'FIXTURE_WATCH_SURVIVED'
"""
        _, output = self.run_launcher('start_invitation.ps1', dict(consumer_enabled=False),
                                      setup=setup, after=after, watch=True)
        self.assertIn('FIXTURE_WATCH_SURVIVED', output)

    def test_short_file_lock_is_retried_in_same_heartbeat_update(self):
        after = r"""
$heartbeatPath = Join-Path $stateDirectory 'invitation-heartbeat.json'
$global:FixtureHeartbeatLock = [System.IO.File]::Open($heartbeatPath, 'Open', 'Read', 'Read')
$global:FixtureRetries = 0
function Start-Sleep {
    param($Seconds,$Milliseconds)
    if($Milliseconds -eq 150){
        $global:FixtureRetries++
        $global:FixtureHeartbeatLock.Dispose()
    }
}
try {
    if(-not (Save-InvitationHeartbeat $false)){throw 'Transient heartbeat lock did not recover'}
    if($global:FixtureRetries -ne 1){throw 'Transient heartbeat lock was not retried once'}
    $saved = Get-Content $heartbeatPath -Raw | ConvertFrom-Json
    if($saved.pid -ne $PID -or $saved.cycle_ok){throw 'Recovered heartbeat contents differ'}
} finally { $global:FixtureHeartbeatLock.Dispose() }
Write-Output 'FIXTURE_SHORT_LOCK_RECOVERED'
"""
        _, output = self.run_launcher('start_invitation.ps1', dict(consumer_enabled=False), after=after)
        self.assertIn('FIXTURE_SHORT_LOCK_RECOVERED', output)
