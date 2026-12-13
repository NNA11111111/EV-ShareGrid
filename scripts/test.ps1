# Chạy test Python (backend + AI Engine) trong Docker, kèm PostgreSQL/PostGIS thật.
#
#   .\scripts\test.ps1                        # backend + ai
#   .\scripts\test.ps1 backend [pytest args]  # ví dụ: backend backend/tests/test_db_harness.py -q
#   .\scripts\test.ps1 ai [pytest args]
#
# Tên project compose suy từ thư mục repo/worktree (ghi đè bằng $env:EVSG_TEST_PROJECT),
# không publish cổng nên nhiều worktree chạy song song được.
# Dùng $args (không có param block) để tham số pytest như -q, -k được chuyển nguyên vẹn.

$Target = 'all'
$PytestArgs = @()
if ($args.Count -gt 0) {
    $Target = [string]$args[0]
    if ($args.Count -gt 1) { $PytestArgs = @($args[1..($args.Count - 1)]) }
}
if (@('all', 'backend', 'ai') -notcontains $Target) {
    Write-Host 'Cách dùng: .\scripts\test.ps1 [all|backend|ai] [pytest args...]'
    exit 2
}
if ($Target -eq 'all' -and $PytestArgs.Count -gt 0) {
    Write-Host "Tham số pytest chỉ dùng với 'backend' hoặc 'ai'."
    exit 2
}

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$project = $env:EVSG_TEST_PROJECT
if (-not $project) {
    $leaf = (Split-Path -Leaf $root).ToLowerInvariant() -replace '[^a-z0-9_-]', '-'
    $project = "evsg-test-$leaf"
}

$services = @()
if ($Target -ne 'ai') { $services += 'backend-tests' }
if ($Target -ne 'backend') { $services += 'ai-tests' }
# backend-tests gọi AI Engine thật (service ai-engine) cho 9 case kiểm chứng.
$build = $services
if ($Target -ne 'ai') { $build += 'ai-engine' }

$compose = @('compose', '-p', $project, '-f', 'docker-compose.test.yml')
$status = 0
try {
    & docker @compose build @build
    if ($LASTEXITCODE -ne 0) {
        $status = 1
    }
    else {
        foreach ($service in $services) {
            Write-Host "==> $service (project $project)"
            & docker @compose run --rm $service @PytestArgs
            if ($LASTEXITCODE -ne 0) { $status = 1 }
        }
    }
}
finally {
    & docker @compose down -v --remove-orphans 2>&1 | Out-Null
}
exit $status
