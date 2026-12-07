# 由 vendor_dsh_full.sh 调起 — 重建 vendor 里的 junction + third-party 依赖
# 不在 bash 里直接干(因为 Windows symlink/junction 必须由 win 侧 PowerShell 落地)
param(
  [Parameter(Mandatory=$true)] [string]$Root
)

$ErrorActionPreference = "Continue"
$cliNm = Join-Path $Root "apps\cli\node_modules"
$deepNm = Join-Path $cliNm "@deepseek-ai"

# ---------- 1) 6 个 third-party 包: 从根的 .pnpm 直接拷贝目标 ----------
$map = @(
  @{ Name = "commander";                  Src = "$Root\node_modules\.pnpm\commander@15.0.0\node_modules\commander" },
  @{ Name = "ajv";                        Src = "$Root\node_modules\.pnpm\ajv@8.20.0\node_modules\ajv" },
  @{ Name = "execa";                      Src = "$Root\node_modules\.pnpm\execa@10.0.1\node_modules\execa" },
  @{ Name = "js-yaml";                    Src = "$Root\node_modules\.pnpm\js-yaml@4.3.2\node_modules\js-yaml" },
  @{ Name = "ws";                         Src = "$Root\node_modules\.pnpm\ws@8.21.3\node_modules\ws" },
  @{ Name = "node-addon-require-builtin"; Src = "$Root\node_modules\.pnpm\node-addon-require-builtin@0.1.9\node_modules\node-addon-require-builtin" }
)
foreach ($m in $map) {
  $dest = Join-Path $cliNm $m.Name
  if (Test-Path $dest) { Remove-Item $dest -Recurse -Force -Confirm:$false -ErrorAction SilentlyContinue }
  if (Test-Path $m.Src) {
    Copy-Item $m.Src $dest -Recurse -Force -ErrorAction SilentlyContinue
  }
}

# ---------- 2) 134 个 @deepseek-ai 包: Junction 指向 vendor 内 packages/ ----------
# 不需要回源 — vendor 拷完后 packages/ 在 vendor 里已镜像, 名字 => packages 相对位置固定
# 我们遍历 vendor 自己的 packages/**/package.json 按 name 索引
$pkgIndex = @{}
Get-ChildItem "$Root\packages" -Recurse -Filter "package.json" -Depth 2 -ErrorAction SilentlyContinue | ForEach-Object {
  try {
    $meta = Get-Content $_.FullName -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
    if ($meta -and $meta.name) {
      $pkgIndex[$meta.name] = $_.Directory.FullName
    }
  } catch { }
}
# vendor/cordis, vendor/include, vendor/loader, vendor/timer, vendor/schemastery 是 dsh 自 vendored 内核
foreach ($v in @("cordis", "include", "loader", "timer", "schemastery")) {
  $vpath = Join-Path $Root "vendor\$v"
  if (Test-Path "$vpath\package.json") {
    try {
      $meta = Get-Content "$vpath\package.json" -Raw | ConvertFrom-Json
      if ($meta -and $meta.name) {
        $pkgIndex[$meta.name] = $vpath
      }
    } catch { }
  }
}
Write-Host "[INDEX] $($pkgIndex.Count) packages indexed"

# 要建的 junction 清单(@deepseek-ai/<name> -> $pkgIndex['@deepseek-ai/<name>'])
New-Item -ItemType Directory -Force -Path $deepNm | Out-Null
$ok = 0; $fail = 0
foreach ($entry in $pkgIndex.GetEnumerator()) {
  $fullName = $entry.Key
  $targetPath = $entry.Value
  if (-not $fullName.StartsWith("@deepseek-ai/")) { continue }
  $shortName = $fullName.Substring("@deepseek-ai/".Length)
  $destPath = Join-Path $deepNm $shortName
  if (Test-Path $destPath) { Remove-Item $destPath -Recurse -Force -Confirm:$false -ErrorAction SilentlyContinue }
  try {
    New-Item -ItemType Junction -Path $destPath -Target $targetPath -ErrorAction Stop | Out-Null
    $ok++
  } catch { $fail++ }
}
Write-Host "[JUNCTION] OK=$ok FAIL=$fail"
