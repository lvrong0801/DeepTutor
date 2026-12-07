# nightly_GO.ps1 — 你早上来一键跑全量 web 场景重探+执行 (内网机器)
#
# 前置:你本机 8200/2026/3782/8931 都活着.
#      8931 死的话 :8200 /api/v2/mcp-servers 选 playwright 重新 start.
#
# 用法:
#   powershell -File scripts/nightly_GO.ps1                    # 全量(默认 full mode)
#   powershell -File scripts/nightly_GO.ps1 -Mode explore_only  # 只探索
#   powershell -File scripts/nightly_GO.ps1 -Mode execute_only  # 只执行(已探索过)
#   powershell -File scripts/nightly_GO.ps1 -Function super-admin-full-business  # 单 function

param(
    [string]$Project = "PR-1",
    [ValidateSet("explore_only", "execute_only", "full")]
    [string]$Mode = "full",
    [string]$Function = ""
)

$ErrorActionPreference = "Stop"
Set-Location D:\A-lvrong\PythonProject\DeepTutor

# 沙箱/代理绕过 + tmpdir 兜底
$env:TMPDIR = "D:\A-lvrong\PythonProject\DeepTutor\data\svc_tmp"
$env:TMP = $env:TMPDIR
$env:TEMP = $env:TMPDIR
Remove-Item Env:http_proxy -ErrorAction SilentlyContinue
Remove-Item Env:https_proxy -ErrorAction SilentlyContinue
Remove-Item Env:HTTP_PROXY -ErrorAction SilentlyContinue
Remove-Item Env:HTTPS_PROXY -ErrorAction SilentlyContinue

Write-Host "`n=== DeepTutor 夜间 web 场景重探+执行 ===" -ForegroundColor Cyan
Write-Host "  project : $Project"
Write-Host "  mode    : $Mode"
if ($Function) { Write-Host "  function: $Function" }

# 1) 起 :8200 / :2026 (若已起会 skip)
Write-Host "`n[1/4] 服务自检 ..." -ForegroundColor Yellow
foreach ($probe in @(
    @{n=":8200"; u="http://127.0.0.1:8200/openapi.json"},
    @{n=":2026"; u="http://127.0.0.1:2026/ok"},
    @{n="8931";  u="http://127.0.0.1:8931/mcp"},
    @{n=":8007"; u="http://127.0.0.1:8007/mcp"}
)) {
    try {
        $r = Invoke-WebRequest -Uri $probe.u -Method GET -TimeoutSec 3 -UseBasicParsing
        Write-Host ("  {0,-7} ok ({1})" -f $probe.n, $r.StatusCode)
    } catch {
        Write-Host ("  {0,-7} FAIL: {1}" -f $probe.n, $_.Exception.Message) -ForegroundColor Red
    }
}

# 2) 启动 5 个 agent fastmcp
Write-Host "`n[2/4] agent fastmcp 服务 ..." -ForegroundColor Yellow
$mcp_ids = @{
    "api"      = "8ba1ff1f-5c60-40f3-a924-65a29cc069dc"
    "perf"     = "9397d38c-bb6b-43cf-aa25-1bffaf63f05f"
    "security" = "2fcaa8b6-66ea-4acc-a912-8d5452d51155"
    "android"  = "007240c5-254f-4bf2-91d6-29d588374556"
    "testcase" = "1e82ec98-d4bd-4dff-a7cb-3ab720725743"
}
foreach ($slug in $mcp_ids.Keys) {
    $id = $mcp_ids[$slug]
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:8200/api/v2/mcp-servers/$id/start" -Method POST -TimeoutSec 30
    Write-Host ("  {0,-10} ok={1} alive={2} pid={3}" -f $slug, $r.ok, $r.alive, $r.pid)
}

# 3) 跑夜间管线
Write-Host "`n[3/4] 跑夜间管线 (PR-1 full scrape + execute) ..." -ForegroundColor Yellow
$pyArgs = @("scripts/nightly_web_explore_and_run.py", "--project", $Project, "--mode", $Mode)
if ($Function) { $pyArgs += @("--function", $Function) }
& .\.venv\Scripts\python.exe @pyArgs

# 4) 报告位置
Write-Host "`n[4/4] 报告位置:" -ForegroundColor Yellow
$latest = Get-ChildItem data\nightly_report_* -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) {
    Write-Host "  📄 $($latest.FullName)\REPORT.md"
    Write-Host "  📊 $($latest.FullName)\raw.json"
    notepad "$($latest.FullName)\REPORT.md"
}
