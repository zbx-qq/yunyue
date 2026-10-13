"""Run Windows deployment launchers with isolated configuration and mocked processes."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell deployment')
class WindowsLauncherTests(unittest.TestCase):
    def run_launcher(self, name, settings, expected_code=0):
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
function Start-Sleep { param($Seconds) }
function Get-CimInstance { param($ClassName,$Filter,$ErrorAction) }
function Start-Process {
    param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle,[switch]$PassThru,$RedirectStandardOutput,$RedirectStandardError)
    $global:YunyueFixtureLaunches.Add([PSCustomObject]@{FilePath=$FilePath;Arguments=$ArgumentList;WindowStyle=$WindowStyle})
    $process = [PSCustomObject]@{Id=(1000+$global:YunyueFixtureLaunches.Count);HasExited=$false}
    $process | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
    return $process
}
& '__SCRIPT__'
ConvertTo-Json -InputObject @($global:YunyueFixtureLaunches.ToArray()) -Compress
""".replace('__USER__', str(root / 'user')).replace('__SCRIPT__', str(script)), encoding='utf-8-sig')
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
