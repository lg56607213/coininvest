# 수집 작업을 백그라운드로 시작한다.
#   .\scripts\collect.ps1 -Mode sample
#   .\scripts\collect.ps1 -Mode full
#   .\scripts\collect.ps1 -Mode full -JobId full-730d-20261211   # 중단된 작업 재개
param(
  [ValidateSet("sample", "full")][string]$Mode = "sample",
  [string]$JobId = "",
  [int]$Days = 0
)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$pidFile = Join-Path $root "data\state\collector.pid"
if (Test-Path $pidFile) {
  $old = Get-Content $pidFile
  if (Get-Process -Id $old -ErrorAction SilentlyContinue) { Write-Host "이미 실행 중 (PID $old). 먼저 .\scripts\stop.ps1"; exit 1 }
}
$agentPid = Join-Path $root "data\state\agent.pid"
if (Test-Path $agentPid) {
  $a = Get-Content $agentPid
  if (Get-Process -Id $a -ErrorAction SilentlyContinue) { Write-Host "실시간 에이전트(PID $a)가 실행 중이며 매시 자동으로 데이터를 동기화합니다. 수집을 따로 돌리려면 먼저 .\scripts\agent-stop.ps1"; exit 1 }
}
$argList = @("-m", "app.jobs.backfill", "--mode", $Mode)
if ($JobId) { $argList += @("--job-id", $JobId) }
if ($Days -gt 0) { $argList += @("--days", "$Days") }
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$out = Join-Path $root "logs\collector-console.out"
$err = Join-Path $root "logs\collector-console.err"
$p = Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
Write-Host "수집 시작 PID=$($p.Id) mode=$Mode. 진행 확인: .\scripts\status.ps1"
