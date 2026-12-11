# 수집 프로세스 상태, 최근 작업, 최근 로그를 표시한다.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$pidFile = Join-Path $root "data\state\collector.pid"
if (Test-Path $pidFile) {
  $procId = Get-Content $pidFile
  if (Get-Process -Id $procId -ErrorAction SilentlyContinue) { Write-Host "수집 실행 중 PID=$procId" } else { Write-Host "PID 파일은 있으나 프로세스 없음(비정상 종료) → .\scripts\restart.ps1" }
} else { Write-Host "수집 프로세스 없음" }
Push-Location $root
& $py -m app.jobs.cli status
Pop-Location
$log = Get-ChildItem (Join-Path $root "logs") -Filter *.log -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($log) { Write-Host "--- $($log.Name)"; Get-Content $log.FullName -Tail 5 }
