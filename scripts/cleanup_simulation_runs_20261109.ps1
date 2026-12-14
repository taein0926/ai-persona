param([switch]$Execute)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$runsRoot = (Resolve-Path -LiteralPath (Join-Path $projectRoot 'output/simulation_runs')).Path
$evidenceRoot = Join-Path $projectRoot 'output/maintenance/simulation_cleanup_20261109'
$keepIds = @('20261103T120134', '20261106T163417')
# 2026-11-09 사용자가 삭제를 지정한 기존 실행만 포함한다. 새 실행은 열거하지 않는다.
$removeIds = @(
    '20261104T045945', '20261104T050042', '20261104T084233', '20261104T090108',
    '20261106T002748', '20261106T025142', '20261106T035903', '20261106T045617',
    '20261106T060347', '20261106T082734', '20261106T083344', '20261106T131031',
    '20261106T131802', '20261106T135546'
)
# 위 목록은 14개다. 보존 2개를 제외한 기존 16개 실행을 모두 정리한다.
if (-not $runsRoot.StartsWith($projectRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw '실행 폴더가 작업 공간 안에 있지 않습니다.'
}
$policy = Get-Content -LiteralPath (Join-Path $projectRoot 'configs/result_retention.json') -Raw | ConvertFrom-Json
if ((@($policy.protected_runs.run_id | Sort-Object) -join ',') -ne (($keepIds | Sort-Object) -join ',')) {
    throw '현재 보존 목록이 이번 정리의 보존 목록과 다릅니다.'
}
& node (Join-Path $PSScriptRoot 'check_result_retention.cjs')
if ($LASTEXITCODE -ne 0) { throw '보존 결과 검사가 실패했습니다.' }
if (Test-Path -LiteralPath (Join-Path $evidenceRoot 'completed.json')) { throw '이미 완료한 정리 작업은 재실행하지 않습니다.' }
New-Item -ItemType Directory -Path $evidenceRoot -Force | Out-Null

function Get-ProtectedSnapshot {
    $rows = foreach ($id in $keepIds) {
        $base = Join-Path $runsRoot $id
        foreach ($file in Get-ChildItem -LiteralPath $base -Recurse -Force -File) {
            if (($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw '보존 폴더에 링크가 있습니다.' }
            [pscustomobject]@{
                path = [IO.Path]::GetRelativePath($projectRoot, $file.FullName)
                bytes = $file.Length
                sha256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    }
    @($rows | Sort-Object path)
}

$targets = foreach ($id in $removeIds) {
    if ($id -in $keepIds -or $id -in $policy.protected_runs.run_id -or $id -notmatch '^\d{8}T\d{6}$') {
        throw "삭제 대상에 보호 실행 또는 잘못된 ID가 있습니다: $id"
    }
    $candidate = Join-Path $runsRoot $id
    if (-not (Test-Path -LiteralPath $candidate -PathType Container)) { throw "삭제 대상이 없습니다: $id" }
    $resolved = (Resolve-Path -LiteralPath $candidate).Path
    if ((Split-Path -Parent $resolved) -ne $runsRoot -or (Split-Path -Leaf $resolved) -ne $id) {
        throw "삭제 대상 경로가 예상 범위를 벗어났습니다: $resolved"
    }
    $items = @(Get-Item -LiteralPath $resolved) + @(Get-ChildItem -LiteralPath $resolved -Recurse -Force)
    if (@($items | Where-Object { ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 }).Count -gt 0) {
        throw "삭제 대상에 링크가 있습니다: $resolved"
    }
    $files = @($items | Where-Object { -not $_.PSIsContainer })
    [pscustomobject]@{ run_id = $id; path = $resolved; files = $files.Count; bytes = ($files | Measure-Object Length -Sum).Sum }
}
$plan = [ordered]@{
    instruction_date = '2026-11-09'
    scope = '사용자가 지정한 두 실행을 제외한 기존 개화산역 실행 폴더만 삭제'
    preserved_runs = $keepIds
    excluded_new_runs = @(Get-ChildItem -LiteralPath $runsRoot -Directory | Where-Object { $_.Name -notin $keepIds -and $_.Name -notin $removeIds } | Select-Object -ExpandProperty Name)
    targets = @($targets)
    total_bytes = ($targets | Measure-Object bytes -Sum).Sum
}
$plan | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $evidenceRoot 'plan.json') -Encoding utf8
if (-not $Execute) {
    [pscustomobject]@{ status = '삭제 전 경로 검증 완료'; targets = $targets.Count; bytes = $plan.total_bytes; preserved = $keepIds; excluded_new_runs = $plan.excluded_new_runs } | ConvertTo-Json
    return
}

$before = @(Get-ProtectedSnapshot)
$before | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $evidenceRoot 'protected_before.json') -Encoding utf8
foreach ($target in $targets) {
    # 삭제 직전에도 실제 경로와 링크 여부를 다시 검사한다. 다른 셸에 경로를 전달하지 않는다.
    $current = Get-Item -LiteralPath $target.path
    if ($current.FullName -ne $target.path -or $current.Parent.FullName -ne $runsRoot -or
        $current.Name -in $keepIds -or ($current.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw '삭제 직전 경로 검증이 실패했습니다.'
    }
    Remove-Item -LiteralPath $target.path -Recurse -Force
}
$after = @(Get-ProtectedSnapshot)
$after | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $evidenceRoot 'protected_after.json') -Encoding utf8
if (@(Compare-Object $before $after -Property path,bytes,sha256).Count -ne 0) { throw '보존 실행의 파일이 변경되었습니다.' }
& node (Join-Path $PSScriptRoot 'check_result_retention.cjs')
if ($LASTEXITCODE -ne 0) { throw '정리 후 보존 결과 검사가 실패했습니다.' }
$remaining = @(Get-ChildItem -LiteralPath $runsRoot -Directory | Select-Object -ExpandProperty Name)
if (@($removeIds | Where-Object { $_ -in $remaining }).Count -gt 0) { throw '삭제 대상 폴더가 남았습니다.' }
$report = [ordered]@{
    status = '지정된 기존 실행 정리 완료'
    finished_at = [DateTimeOffset]::Now.ToString('o')
    removed_runs = $removeIds
    removed_bytes = $plan.total_bytes
    protected_files_verified = $after.Count
    protected_files_unchanged = $true
    remaining_runs = $remaining
    shared_inputs_fds_and_tjunction_untouched = $true
}
$report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $evidenceRoot 'completed.json') -Encoding utf8
$report | ConvertTo-Json -Depth 6
