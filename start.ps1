param([switch]$Demo)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$installMarker = Join-Path $PSScriptRoot '.venv\.dependencies-installed'
if (-not (Test-Path -LiteralPath $taskPython)) {
    & py -3.11 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw '需要 Python 3.11（64 位），请安装后重试。' }
}
if (-not (Test-Path -LiteralPath $installMarker)) {
    & $taskPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw '项目依赖安装失败，请检查网络后重试。' }
    New-Item -ItemType File -Path $installMarker -Force | Out-Null
}
if ($Demo) { & $taskPython -m shadowcommentator --demo }
else { & $taskPython -m shadowcommentator }
exit $LASTEXITCODE
