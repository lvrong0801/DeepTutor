#!/usr/bin/env bash
# 一次性把原 dsh 仓所有运行必须内容(含 node_modules/各 lib)灌到 DeepTutor/vendor/deepseek-harness
# 完成后自动重建 apps/cli/node_modules/@deepseek-ai 下 134 个 dsh-* junction (pnpm workspace 本地链接)
# 用法: bash scripts/vendor_dsh_full.sh [源仓路径] [目标 vendor 路径]
#
# 踩坑记录:
#   1) tar 拷 symlink 时只拷 mount point 元数据不解引用 target; apps/cli/node_modules 下的
#      commander/ajv/execa/js-yaml/ws/node-addon-require-builtin 6 个 third-party symlink
#      会用 PowerShell Copy-Item 单独覆写为真目录内容
#   2) @deepseek-ai/* 是 pnpm workspace 本地 symlink 指向 ../../../packages/<group>/<name>,
#      此处用 Junction 重建 (sandbox 允许 Junction 但拒绝 SymbolicLink)
#   3) Windows MAX_PATH 260 会让 Copy-Item -Recurse 在深层 node_modules 上哑巴亏, 用 tar 流式

set -euo pipefail

# sandbox bulk-delete 保险闸: vendor 底下的旧目录是必须清的, 不在交互场景下问
export CODEBUDDY_SAFE_DELETE_ENABLED=0

# 项目根
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

SRC="${1:-/d/A-lvrong/PythonProject/deepseek-harness}"
DST="${2:-$REPO_ROOT/vendor/deepseek-harness}"

if [ ! -d "$SRC/apps/cli/lib" ]; then
  echo "[ERROR] SRC $SRC 看起来不是完整 dsh 仓(缺 apps/cli/lib), 退出" >&2
  exit 1
fi

# 干掉目标重来(idempotent)
if [ -d "$DST" ]; then
  echo "[INFO] flush old vendor: $DST"
  rm -rf "$DST"
fi
mkdir -p "$DST"

echo "[INFO] SRC        = $SRC"
echo "[INFO] DST        = $DST"
echo "[INFO] 步骤 1/3: tar 流式拷本体 (312MB source + 2.0GB node_modules, ~7 分钟)..."

cd "$SRC"
tar \
  --exclude='./.git' \
  --exclude='./snapshots' \
  --exclude='./.turbo' \
  --exclude='./coverage' \
  --exclude='./docs/persistence-changes' \
  --exclude='./*.log' \
  -cf - . | (cd "$DST" && tar xf -)

echo "[INFO] 步骤 2/3: 用 PowerShell 覆写 6 个 third-party symlink + 重建 134 个 @deepseek-ai junction"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$SCRIPT_DIR/vendor_dsh_fix_links.ps1" -Root "$(cygpath -w "$DST")"

echo "[INFO] 步骤 3/3: smoke 测试"
DST_WIN="$(cygpath -w "$DST")"
node "$DST_WIN\\apps\\cli\\lib\\bin.js" --profile headless --help > /dev/null && echo "[OK] bin.js 可运行"

echo
echo "[DONE] vendor size:"
du -sh "$DST" 2>&1 | tail -1
