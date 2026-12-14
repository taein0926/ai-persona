param([Parameter(Mandatory=$true)][string]$RunId)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $projectRoot
if ($RunId -notmatch '^\d{8}T\d{6}$') { throw '실행 번호 형식 오류' }
$statusDirectory = Join-Path $projectRoot 'output/maintenance/gemma_option_apply'
New-Item -ItemType Directory -Path $statusDirectory -Force | Out-Null
$statusPath = Join-Path $statusDirectory ($RunId + '.json')
function Write-ApplyStatus([string]$State,[string]$Message) {
    @{state=$State;message=$Message;run_id=$RunId;pid=$PID;updated_at=[DateTime]::UtcNow.ToString('o')} |
        ConvertTo-Json | Set-Content -LiteralPath $statusPath -Encoding utf8
}
try {
    docker compose exec -T app python -c "print('후속 적용 작업의 Docker 접근 확인 완료')"
    if ($LASTEXITCODE -ne 0) { throw '후속 적용 작업에서 Docker에 접근할 수 없습니다.' }
    Write-ApplyStatus 'waiting' '사용자 요청에 따라 현재 계산 완료를 기다리는 중'
    $progressPath = Join-Path $projectRoot ('output/simulation_runs/' + $RunId + '/progress.json')
    while ($true) {
        $progress = Get-Content -LiteralPath $progressPath -Raw | ConvertFrom-Json
        if ($progress.state -eq 'failed') { throw '계산이 실패하여 자동 적용하지 않았습니다.' }
        if ($progress.state -eq 'completed') { break }
        Start-Sleep -Seconds 15
    }
    # 다른 계산이 추가로 시작됐으면 그 계산도 중단하지 않는다.
    while ($true) {
        $active = Get-ChildItem -LiteralPath (Join-Path $projectRoot 'output/simulation_runs') -Directory | Where-Object {
            $jobPath = Join-Path $_.FullName 'job.json'
            $otherProgress = Join-Path $_.FullName 'progress.json'
            (Test-Path -LiteralPath $jobPath) -and (Test-Path -LiteralPath $otherProgress) -and
                ((Get-Content -LiteralPath $otherProgress -Raw | ConvertFrom-Json).state -in @('preparing','queued','running','saving'))
        }
        if (!$active) { break }
        Start-Sleep -Seconds 15
    }
    node scripts/check_result_retention.cjs
    if ($LASTEXITCODE -ne 0) { throw '보존 결과 검증 실패' }
    Write-ApplyStatus 'applying' '계산 완료 확인 후 Gemma 옵션명을 적용하는 중'
    docker compose restart app
    if ($LASTEXITCODE -ne 0) { throw '서버 재시작 실패' }
    docker compose exec -T app python scripts/rename_saved_gemma_options.py --apply
    if ($LASTEXITCODE -ne 0) { throw '저장 옵션 변경 실패' }
    node scripts/check_result_retention.cjs
    if ($LASTEXITCODE -ne 0) { throw '옵션 변경 후 계산 결과 해시 검증 실패' }
    Write-ApplyStatus 'completed' 'Gemma 옵션명 적용 완료·기존 계산 결과 해시 유지 확인'
} catch {
    Write-ApplyStatus 'failed' $_.Exception.Message
    throw
}
