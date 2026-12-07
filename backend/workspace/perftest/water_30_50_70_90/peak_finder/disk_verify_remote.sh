#!/usr/bin/env bash
echo '===> v2 主进程活性 ==='
ps -p 1005302 -o pid,etime,cmd 2>/dev/null || echo DEAD
echo

echo '===> 最新日志 ==='
tail -2 /root/perftest/all_v2/logs_peak/queue_v2.out
echo

echo '===> 浓缩件保留情况 ==='
echo "all_v2/results 顶层浓缩件: $(find /root/perftest/all_v2/results -maxdepth 2 -type f -name '*.json' | wc -l)"
echo "sweep/results 浓缩件:      $(find /root/perftest/sweep/results -maxdepth 2 -type f -name '*.json' | wc -l)"
echo "sweep/results_extend:      $(find /root/perftest/sweep/results_extend -maxdepth 2 -type f -name '*.json' | wc -l)"
echo "peak:                      $(find /root/perftest/all_v2/results_ds_glm_peak -maxdepth 2 -type f -name '*.json' | wc -l)"
echo "water_4t:                  $(find /root/perftest/all_v2/results_water_4t -maxdepth 2 -type f -name '*.json' | wc -l)"
echo

echo '===> 抽样验证 JSON 可读 ==='
/root/perftest/server_bundle_scenarios/.venv/bin/python - <<'PY'
import json, glob
for pat in ['/root/perftest/all_v2/results/S-DS-WATER_DS/*.json','/root/perftest/sweep/results/SWEEP-GLM-PROD/*.json','/root/perftest/all_v2/results_ds_glm_peak/*/*.json']:
    fs = glob.glob(pat)
    if fs:
        d = json.load(open(fs[0]))
        print(f"  OK {fs[0]}: keys={list(d.keys())[:6]}")
    else:
        print(f"  WARN no files for {pat}")
PY
echo

echo '===> 剩余磁盘 /root/perftest 大头 ==='
df -h /root
du -x -sh /root/perftest/* 2>/dev/null | sort -h
