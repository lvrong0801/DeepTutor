#!/usr/bin/env bash
# LIMIT_BREAK 迁移引导脚本 — 在任何 Linux 机器一键安装依赖并准备压测
# 用法:
#   tar xzf LIMIT_BREAK_migrate_<ts>.tar.gz
#   cd LIMIT_BREAK_migrate_<ts>
#   bash bootstrap.sh
#
# 完成后:
#   ./.venv/bin/python run_local.py S-KIMI-WATER_DS-LIMIT --key-idx 0     # 本地直跑
#   或者把 plans/ 推到另一台压测机并走 nohup bash limit_break_run.sh

set -e
cd "$(dirname "$0")"
HERE="$(pwd)"
echo "==> bootstrap LIMIT_BREAK in ${HERE}"

# 1. Python 3.10+ 必须就位 (3.11 推荐, 与压测机对齐)
if command -v python3.11 >/dev/null 2>&1; then
    PY=python3.11
elif command -v python3.10 >/dev/null 2>&1; then
    PY=python3.10
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "[fatal] 找不到 python3.10+ 可执行文件. 请先安装 python3.11"
    exit 2
fi
echo "==> use PY=$($PY -V)"

# 2. 建 venv
VENV="${HERE}/.venv"
if [ ! -d "${VENV}" ]; then
    "$PY" -m venv "${VENV}"
    echo "==> created venv ${VENV}"
fi
PYV="${VENV}/bin/python"
"${PYV}" -m pip install --upgrade pip --quiet

# 3. 装依赖
#   与压测机 101.201.72.11 对齐 (evalscope 1.14.1 + tiktoken + aiohttp + requests + paramiko)
echo "==> pip install (evalscope 1.14.1 等依赖, 1-3 min)"
"${PYV}" -m pip install --quiet \
    "evalscope[perf]==1.14.1" \
    "tiktoken>=0.5" \
    "aiohttp>=3.9" \
    "requests>=2.31" \
    "paramiko>=3.4" \
    "loguru" \
    "tqdm"

# 4. 自检
"${PYV}" - <<'PYEOF'
import evalscope, tiktoken, aiohttp, requests, paramiko
print(f"  evalscope {evalscope.__version__}")
print(f"  tiktoken  {tiktoken.__version__}")
print(f"  aiohttp   {aiohttp.__version__}")
print(f"  requests  {requests.__version__}")
print(f"  paramiko  {paramiko.__version__}")
from evalscope.perf.arguments import Arguments
from evalscope.perf.main import run_perf_benchmark
print("  evalscope perf module OK")
PYEOF

# 5. 权限
chmod +x "${HERE}/run_local.py" "${HERE}/limit_break_run.sh" 2>/dev/null || true

echo
echo "==> bootstrap 完成"
echo "    run_local.py 本地直跑示例:"
echo "    ${PYV} ${HERE}/run_local.py S-KIMI-WATER_DS-LIMIT --key-idx 0 --only 144 --dry-run"
echo
echo "    多 key 分片并行 (KIMI 5 keys):"
echo "    for i in 0 1 2 3 4; do"
echo "      nohup ${PYV} ${HERE}/run_local.py S-KIMI-WATER_DS-LIMIT --key-idx \$i \\"
echo "        > ${HERE}/results_limit_break_local/_k\${i}.log 2>&1 &"
echo "    done"
