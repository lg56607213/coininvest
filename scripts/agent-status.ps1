# 실시간 감시 에이전트 상태: 프로세스, 연결·지연·신호 요약, 최근 로그
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root "data\state\agent.pid"
$url = "http://127.0.0.1:8765"
if (Test-Path $pidFile) {
  $procId = Get-Content $pidFile
  if (Get-Process -Id $procId -ErrorAction SilentlyContinue) { Write-Host "에이전트 실행 중 PID=$procId  화면: $url" }
  else { Write-Host "PID 파일은 있으나 프로세스 없음(비정상 종료) → .\scripts\agent-start.ps1" }
} else { Write-Host "에이전트 꺼짐 → .\scripts\agent-start.ps1" }
try {
  $h = Invoke-RestMethod "$url/api/health" -TimeoutSec 5
  Write-Host ("연결 정상: {0} / WS 연결 {1} / 종목 {2} / 초당 메시지 {3} / 지연 종목 {4} / 기준 넘은 종목 {5}" -f $h.ok, $h.connected, $h.symbols, $h.msgs_per_sec, $h.stale, $h.triggered)
  Write-Host ("지연(거래소→화면) p50={0}ms p95={1}ms (표본 {2})" -f $h.lag_ms.p50, $h.lag_ms.p95, $h.lag_ms.n)
  Write-Host ("REST 동기화: 진행 중={0} 마지막 작업={1} 오류={2}" -f $h.sync.running, $h.sync.last_job_id, $h.sync.last_error)
} catch { Write-Host "화면 서버 응답 없음 ($url)" }
$log = Join-Path $root "logs\agent.log"
if (Test-Path $log) { Write-Host "--- agent.log"; Get-Content $log -Tail 5 }
