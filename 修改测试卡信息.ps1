# 仅修改本机加密测试卡数据；不启动浏览器或生产服务。
$ErrorActionPreference = 'Stop'
$cardConfigPython = Join-Path $PSScriptRoot '.venv-webhook\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $cardConfigPython)) {
    throw '未找到项目 Python 环境。'
}
& $cardConfigPython -B (Join-Path $PSScriptRoot 'billing_test_secrets.py') --interactive
exit $LASTEXITCODE
