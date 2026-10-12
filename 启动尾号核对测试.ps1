$ErrorActionPreference = 'Stop'
$cardCheckPython = Join-Path $PSScriptRoot '.venv-webhook\Scripts\python.exe'
& $cardCheckPython -B (Join-Path $PSScriptRoot 'run_bank_card_check.py') @args
exit $LASTEXITCODE
