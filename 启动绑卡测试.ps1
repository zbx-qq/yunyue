# 独立手动入口；不重启接收服务/消费者，不写入生产任务队列。
$ErrorActionPreference = 'Stop'
$billingTestPython = Join-Path $PSScriptRoot '.venv-webhook\Scripts\python.exe'
$billingTestScript = Join-Path $PSScriptRoot 'run_bank_card_test.py'
if (-not (Test-Path -LiteralPath $billingTestPython)) {
    throw '未找到项目 Python 环境。'
}
& $billingTestPython -B $billingTestScript @args
exit $LASTEXITCODE
