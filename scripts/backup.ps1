# data/(raw, state, reports)를 backups/ 아래 zip으로 백업한다. 수집 중이면 먼저 중지 권장.
#   .\scripts\backup.ps1
#   복원: Expand-Archive backups\coin-radar-YYYYMMDD-HHmm.zip -DestinationPath . -Force
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root "data\state\collector.pid"
if (Test-Path $pidFile) { Write-Warning "수집 실행 중일 수 있음. 일관된 백업을 위해 .\scripts\stop.ps1 후 실행 권장" }
$dest = Join-Path $root "backups"
New-Item -ItemType Directory -Force $dest | Out-Null
$name = "coin-radar-{0}.zip" -f (Get-Date -Format "yyyyMMdd-HHmm")
$zip = Join-Path $dest $name
Push-Location $root
try { Compress-Archive -Path "data" -DestinationPath $zip -CompressionLevel Optimal }
finally { Pop-Location }
$size = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "백업 완료: $zip ($size MB)"
