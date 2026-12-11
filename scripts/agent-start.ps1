# 실시간 감시 에이전트를 백그라운드로 시작한다. 화면: http://127.0.0.1:8765
#   .\scripts\agent-start.ps1               # 백그라운드
#   .\scripts\agent-start.ps1 -Foreground   # 현재 창에서 실행(Ctrl+C로 종료)
param([switch]$Foreground)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$pidFile = Join-Path $root "data\state\agent.pid"
$collectorPid = Join-Path $root "data\state\collector.pid"
$url = "http://127.0.0.1:8765"
if (Test-Path $pidFile) {
  $old = Get-Content $pidFile
  if (Get-Process -Id $old -ErrorAction SilentlyContinue) { Write-Host "에이전트가 이미 실행 중 (PID $old). 화면: $url"; exit 0 }
}
if (Test-Path $collectorPid) {
  $c = Get-Content $collectorPid
  if (Get-Process -Id $c -ErrorAction SilentlyContinue) { Write-Host "과거 수집 작업(PID $c)이 실행 중입니다. 같은 파일에 쓰므로 끝난 뒤 시작하세요 (.\scripts\stop.ps1)"; exit 1 }
}
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null
if ($Foreground) {
  Push-Location $root
  & $py -m app.live.agent
  Pop-Location
  exit $LASTEXITCODE
}
$out = Join-Path $root "logs\agent-console.out"
$err = Join-Path $root "logs\agent-console.err"
$p = Start-Process -FilePath $py -ArgumentList @("-m", "app.live.agent") -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
Start-Sleep -Seconds 4
if ($p.HasExited) { Write-Host "시작 실패. 로그 확인: $err"; Get-Content $err -Tail 20; exit 1 }
Write-Host "에이전트 시작 PID=$($p.Id). 화면: $url  상태: .\scripts\agent-status.ps1"
