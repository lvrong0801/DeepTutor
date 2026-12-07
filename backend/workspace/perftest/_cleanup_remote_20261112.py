"""压测机 2026-11-12 清理脚本 (Stage 3-6)

在阿里云 101.201.72.11 /root/perftest 上:
- Stage 3: 删除 A 类 4 个老目录 (server_bundle_scenarios / sweep / _longbench / corpus_long)
- Stage 4: 删除根目录散落 rerun/out
- Stage 5: 删除 all_v2 下散落 out/sh/log
- Stage 6: 删除 __pycache__

保护: all_v2/results / results_all_v2_20261107 / results_limit_break / results_night2_20261110 /
     results_water_v2 / results_ds_glm_peak / plans* / bin* / bundle_gen* / corpus.json / creds.py /
     remote_ready.py / monitor / _scratch / _archive_20*
"""
import sys, time
sys.path.insert(0, '.')
from creds import ssh_client, sudo_exec

def run(cli, c, label, t=30):
    t0 = time.time()
    _, out, err = sudo_exec(cli, c, timeout=t)
    o = out.read().decode(errors='replace')
    e = err.read().decode(errors='replace')
    print(f'[{label}] ({time.time()-t0:.1f}s)')
    if o.strip():
        print(o[:1800])
    if e.strip():
        print('STDERR:', e[:1500])
        print()
    return o

cli = ssh_client()

print('=========== Stage 2b: 备份可读性验证 ===========')
for arc in ('server_bundle_scenarios', 'sweep', '_longbench', 'corpus_long'):
    run(cli,
        f'tar tzf /root/perftest/_archive_20261112/{arc}_20261112.tar.gz 2>&1 | head -3 && '
        f'echo \"... [entries count]:\" && tar tzf /root/perftest/_archive_20261112/{arc}_20261112.tar.gz 2>&1 | wc -l',
        f'verify {arc}.tar.gz', t=60)

print()
print('=========== Stage 3: 删除 A 类 4 个老目录 ===========')
for d in ('server_bundle_scenarios', 'sweep', '_longbench', 'corpus_long'):
    run(cli, f'rm -rf /root/perftest/{d} && echo OK_removed_{d}', f'rm {d}', t=60)

print()
print('=========== Stage 4: 删除根目录散落 rerun/out ===========')
root_files = [
    'ds_rerun.sh', 'ds_rerun.out', 'glm_rerun.sh', 'glm_rerun.out',
    'prod_water7090.sh', 'prod_water7090.out',
    'prod_water7090_b.sh', 'prod_water7090_b.out',
    'ps012_run.sh', 'ps012_run.out',
    'rerun_queue.out', 'queue_server.out',
]
for f in root_files:
    run(cli, f'rm -f /root/perftest/{f} && echo OK_{f}', f'rm {f}', t=15)

print()
print('=========== Stage 5: 删除 all_v2 下散落 out/sh/log ===========')
v1_files = [
    'agent_GLM_water_20261104_094037.out', 'agent_GLM_water_20261104_094336.out',
    'agent_watchdog.log', 'agent_watchdog.sh',
    'agent_water_ds_glm.out', 'agent_water_kimi.out', 'agent_water_sched.out',
    'calib_all3.out', 'calib_all.out', 'calib_ds.out', 'calib_gk.out',
    'extend128k_20261107.out.ds', 'extend128k_20261107.out.glm', 'extend128k_20261107.out.kimi',
    'kimi_shorts_20261104_071702.out', 'kimi_shorts_20261104_071856.out', 'kimi_shorts_20261104_071956.out',
    'kimi_water_ds_20261104_074918.out', 'kimi_water_ds_20261104_0749.out',
    'queue_all.out', 'queue_all.out.k1banned_20261106_1945',
    'queue_all_v2_20261103_185245.out', 'queue_all_v2_20261103_185305.out',
    'queue_all_v2_20261103_185347.out', 'queue_all_v2_20261103_211431.out',
    'queue_all_v2_20261103_211509.out', 'queue_all_v2_20261103_212718.out',
    'queue_all_v2_20261104_033011.out', 'queue_all_v2_20261104_071213.out',
    'queue_all_v2_20261104_092338.out',
    'regen_20261107.out.ds', 'regen_20261107.out.glm', 'regen_20261107.out.kimi',
    'remix_20261107.out',
    'run_agent_side.sh', 'run_kimi_shorts.sh', 'run_kimi_water_ds.sh', 'run_queue_all_v2.sh',
    'splitkey_128k.out',
    'stop_all_remote.sh', 'watchdog.log', 'watchdog_v2.sh',
]
for f in v1_files:
    run(cli, f'rm -f /root/perftest/all_v2/{f} && echo OK_{f}', f'rm all_v2/{f}', t=10)

print()
print('=========== Stage 6: __pycache__ ===========')
run(cli, 'rm -rf /root/perftest/all_v2/__pycache__ /root/perftest/__pycache__ && echo OK_pycache', 'rm __pycache__', t=15)

print()
print('=========== Stage 7: 盘点保留目录 + 磁盘 ===========')
run(cli, 'ls -la /root/perftest/', 'top after')
run(cli, 'ls -la /root/perftest/all_v2/', 'all_v2 after')
run(cli, 'df -h /root', 'disk after')
run(cli, 'du -sh /root/perftest 2>/dev/null', 'perftest total')

cli.close()
