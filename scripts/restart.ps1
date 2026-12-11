# 중지 후 마지막 미완료 작업(running/banned/failed)을 같은 job-id로 재개한다. 완료된 종목·데이터셋은 건너뛴다.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
& (Join-Path $PSScriptRoot "stop.ps1")
Push-Location $root
$last = & $py -m app.jobs.cli last-incomplete
Pop-Location
if (-not $last) { Write-Host "재개할 미완료 작업 없음. 새로 시작: .\scripts\collect.ps1 -Mode full"; exit 0 }
$jobId, $mode = $last.Split(" ")
Write-Host "재개: $jobId ($mode)"
& (Join-Path $PSScriptRoot "collect.ps1") -Mode $mode -JobId $jobId
