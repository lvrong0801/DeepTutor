#!/usr/bin/env bash
# 检查 30min 老档浓缩件里有什么字段可作 1200s 稳态重算的凭据
PY=/root/perftest/server_bundle_scenarios/.venv/bin/python

echo '===> 字段样本 (S-DS-WATER_DS-4T) ==='
$PY - <<'PY'
import json, glob
fs = sorted(glob.glob('/root/perftest/all_v2/results_water_4t/S-DS-WATER_DS-4T/c*.json'))
for f in fs[:2]:
    d = json.load(open(f))
    m = d.get('metrics', {})
    fl = d.get('flat', {})
    print('  file:', f)
    print('    metrics:', sorted(m.keys()))
    print('    flat:', sorted(fl.keys()))
    print('    top:', sorted(d.keys()))
    print()
PY

echo '===> evalscope per-request trace 是否还在 ==='
echo "-- water_4t evalscope:"
ls /root/perftest/all_v2/results_water_4t/S-DS-WATER_DS-4T/evalscope 2>&1 | head -5 || true
echo "-- peak evalscope:"
ls /root/perftest/all_v2/results_ds_glm_peak/S-DS-WATER_DS-PEAK/evalscope 2>&1 | head -5 || true

echo '===> sweep_summary.json 字段 ==='
$PY - <<'PY'
import json, glob
for f in glob.glob('/root/perftest/all_v2/results_water_4t/S-DS-WATER_DS-4T/sweep_summary.json'):
    d = json.load(open(f))
    print('  keys:', sorted(d.keys()))
    if 'by_tier' in d:
        t0 = d['by_tier'][0]
        print('  by_tier[0] keys:', sorted(t0.keys()))
PY

echo '===> 本地已有拉回的浓缩件情况 (DS_4T 在本地 peak_finder 里吗) ==='
echo "略 - 仅远端核对"
