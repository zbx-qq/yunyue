$ErrorActionPreference = 'Stop'
$cardCheckPython = Join-Path $PSScriptRoot '.venv-webhook\Scripts\python.exe'
& $cardCheckPython -B (Join-Path $PSScriptRoot 'billing_card_check_server.py') @args
exit $LASTEXITCODE
