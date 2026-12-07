# DeepTutor :3782 standalone server 启动脚本(直接用 server.js 绝对路径)
# 用法:在任何目录都行(脚本会自己定位 web\ 根)
#   cd D:\A-lvrong\PythonProject\DeepTutor\web
#   .\start-3782.ps1

# UTF-8 输出,避免中文乱码
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

# 找脚本所在目录作为 web\ 根,顺便 fallback 到当前目录
$webRoot = $PSScriptRoot
if (-not $webRoot) { $webRoot = (Get-Location).Path }

$serverJs = Join-Path $webRoot ".next\standalone\server.js"
if (-not (Test-Path $serverJs)) {
    Write-Host "ERROR: $serverJs 不存在,请先 npm run build" -ForegroundColor Red
    exit 1
}

$env:PORT = "3782"
$env:BACKEND_PORT = "8200"
$env:HOSTNAME = "0.0.0.0"

# 显式清代理(防 IDE 沙箱或其他环境把 standalone server 的 fetch 转发错)
Remove-Item Env:HTTP_PROXY -ErrorAction SilentlyContinue
Remove-Item Env:HTTPS_PROXY -ErrorAction SilentlyContinue
Remove-Item Env:http_proxy -ErrorAction SilentlyContinue
Remove-Item Env:https_proxy -ErrorAction SilentlyContinue
$env:NO_PROXY = "localhost,127.0.0.1,::1"
$env:no_proxy = "localhost,127.0.0.1,::1"

Write-Host "=== :3782 standalone server ===" -ForegroundColor Green
Write-Host "webRoot   = $webRoot"
Write-Host "server.js = $serverJs"
Write-Host "PORT=$env:PORT; BACKEND_PORT=$env:BACKEND_PORT; HOSTNAME=$env:HOSTNAME"
Write-Host ""

# node 直接传 server.js 绝对路径,不依赖 cwd
& node $serverJs
