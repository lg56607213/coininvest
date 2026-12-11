# 실행 중인 수집 작업을 중지한다. Parquet는 원자적 교체로 저장되므로 중지해도 파일이 깨지지 않는다.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root "data\state\collector.pid"
if (-not (Test-Path $pidFile)) { Write-Host "실행 중인 수집 작업 없음"; exit 0 }
$procId = Get-Content $pidFile
$proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
if ($proc) { Stop-Process -Id $procId -Confirm:$false; Write-Host "중지함 PID=$procId" } else { Write-Host "프로세스 없음 (PID $procId)" }
Remove-Item $pidFile -Confirm:$false
