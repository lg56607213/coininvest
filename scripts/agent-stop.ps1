# 실시간 감시 에이전트를 중지한다. Parquet는 원자적 교체로 저장되므로 중지해도 파일이 깨지지 않는다.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root "data\state\agent.pid"
if (-not (Test-Path $pidFile)) { Write-Host "실행 중인 에이전트 없음"; exit 0 }
$procId = Get-Content $pidFile
$proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
if ($proc) { Stop-Process -Id $procId -Confirm:$false; Write-Host "에이전트 중지 PID=$procId" } else { Write-Host "프로세스 없음 (PID $procId)" }
Remove-Item $pidFile -Confirm:$false -ErrorAction SilentlyContinue
