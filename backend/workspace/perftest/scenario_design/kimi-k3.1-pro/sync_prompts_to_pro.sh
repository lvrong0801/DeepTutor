#!/usr/bin/env bash
# kimi-k3.1-pro 复测 prompt 语料准备脚本
#
# 现状: sweep/bundle_gen/prompts/KIMI_<IO>.txt 是 K3 复测时在压测机
#       build_gen_prompts.py 实测校准过的 8 份语料 (360 行 / 64 行)。
# 目标: 在压测机 /root/perftest/all_v2/bundle_gen/prompts/ 下生成
#       KIMI_PRO_<IO>.txt, 字节内容与 K3 完全一致 (tiktoken 长度上下文无关,
#       K3.1-Pro 只在网关侧校准输入 token, prompt 文本字节可复用)。
#
# 用法(压测机 101.201.72.11 上跑):
#   ssh jstoken@101.201.72.11
#   sudo -n bash -c 'cd /root/perftest/all_v2/bundle_gen/prompts && bash -s' < sync_prompts_to_pro.sh
#
# 或者本地 push 后由 push_new_scenarios.py 顺带调用。

set -e
PROMPTS="${1:-/root/perftest/all_v2/bundle_gen/prompts}"
cd "$PROMPTS"
for f in KIMI_*.txt; do
  new="${f/KIMI_/KIMI_PRO_}"
  if [ ! -f "$new" ]; then
    cp -v "$f" "$new"
  fi
  # 字节级一致性校验 (重命名后 md5 必须一致)
  if ! md5sum -c <(md5sum "$f" "$new" | awk '{print $1"  "$2}' | sort -u | wc -l | grep -q '^1$' && echo "OK") 2>/dev/null; then
    a=$(md5sum "$f" | awk '{print $1}')
    b=$(md5sum "$new" | awk '{print $1}')
    if [ "$a" != "$b" ]; then
      echo "MD5 MISMATCH $f vs $new" >&2
      exit 1
    fi
  fi
done
echo "OK: 8 份 KIMI_PRO_*.txt 已就位且 md5 与 KIMI 原版一致"
ls -1 "$PROMPTS"/KIMI_PRO_*.txt
