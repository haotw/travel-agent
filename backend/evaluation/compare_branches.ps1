# 自动对比两个分支的端到端评测指标
#
# 用法（在 backend 目录，或任意目录调用脚本）：
#   .\evaluation\compare_branches.ps1                       # main vs 当前分支，跑 smoke 3 条
#   .\evaluation\compare_branches.ps1 -Set full             # 跑全部 10 条
#   .\evaluation\compare_branches.ps1 -Baseline main -After feature/xxx
#
# 它做四件事：
# 1. 用 git worktree 把两个分支分别检出到临时目录，不打断你当前的工作区；
# 2. 把主仓库的 .env 复制进临时目录（.env 不随 git 走），再各跑一遍 test_e2e；
# 3. 收集两份 e2e_metrics.json；
# 4. 调 compare_metrics.py 生成报告，硬指标退步时退出码为 1（可直接当门禁用）。
param(
    [string]$Baseline = "main",
    [string]$After = "",
    [string]$Set = "smoke",
    [string]$Output = ""
)

$ErrorActionPreference = "Stop"

$repo = (git rev-parse --show-toplevel).Trim()
if (-not $After) {
    $After = (git branch --show-current).Trim()
}
if (-not $Output) {
    $Output = Join-Path $repo "backend\evaluation\compare_report.md"
}

$python = Join-Path $repo "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "找不到 venv Python：$python"
}

$root = Join-Path $repo ".eval-worktrees"
$baseWt = Join-Path $root "baseline"
$afterWt = Join-Path $root "after"

function Clear-Worktrees {
    git worktree remove --force $baseWt 2>$null
    git worktree remove --force $afterWt 2>$null
    Remove-Item -Recurse -Force $root -ErrorAction SilentlyContinue
}

function Invoke-Side {
    param($worktree, $outJson)
    $backend = Join-Path $worktree "backend"
    $envFile = Join-Path $repo "backend\.env"
    if (Test-Path $envFile) {
        Copy-Item $envFile (Join-Path $backend ".env") -Force
    }
    Push-Location $backend
    try {
        $env:E2E_SET = $Set
        $env:LANGSMITH_TRACING = "false"
        & $python -m pytest evaluation/test_e2e.py -q --no-header
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "评测有失败用例（退出码 $LASTEXITCODE），仍继续对比；详情看报告"
        }
    } finally {
        Pop-Location
    }
    $metrics = Join-Path $backend "evaluation\e2e_metrics.json"
    if (-not (Test-Path $metrics)) {
        throw "没有生成指标文件：$metrics（分支上可能还没有 evaluation/test_e2e.py）"
    }
    Copy-Item $metrics $outJson -Force
}

Clear-Worktrees
New-Item -ItemType Directory -Force -Path $root | Out-Null

try {
    git worktree add --detach $baseWt $Baseline | Out-Null
    git worktree add --detach $afterWt $After | Out-Null

    $baseJson = Join-Path $root "baseline.json"
    $afterJson = Join-Path $root "after.json"

    Write-Host "=== 跑基线：$Baseline（$Set）==="
    Invoke-Side $baseWt $baseJson
    Write-Host "=== 跑改动：$After（$Set）==="
    Invoke-Side $afterWt $afterJson

    & $python (Join-Path $repo "backend\evaluation\compare_metrics.py") $baseJson $afterJson --out $Output
    $code = $LASTEXITCODE
    Write-Host "报告：$Output"
    exit $code
} finally {
    Clear-Worktrees
}
