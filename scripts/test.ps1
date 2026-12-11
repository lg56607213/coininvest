# 오프라인 테스트(모의 데이터). -Live 를 주면 실제 Bybit 공개 API 테스트도 실행.
param([switch]$Live)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
Push-Location $root
try {
  & $py -m pytest -q
  if ($Live) { & $py -m pytest -q -m live }
} finally { Pop-Location }
