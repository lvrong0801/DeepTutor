# -*- coding: utf-8 -*-
"""临时运维脚本: 响应研发优化模型, 暂停远端所有压测负载进程(只杀进程, 不删任何数据/脚本)."""
import sys
import ssh_manage

cli = ssh_manage.connect()

def run(label, cmd, timeout=60):
    code, o, e = ssh_manage.run(cli, cmd, timeout=timeout)
    print(f"=== {label} (exit={code})")
    if o.strip():
        print(o.strip())
    if e.strip():
        print("STDERR:", e.strip())
    return code, o, e

# 1. 摸底: 当前在跑的压测相关进程
run("摸底", "ps -ef | grep -E '[a]gent_runner|[t]ier_runner|[a]gent_water_sched|[w]atchdog|[r]un_queue|[r]un_agent_side|[p]erf_test' || echo NONE-RUNNING")

# 2. 依次停: 先看门狗(防止自动重启调度器), 再调度器, 再队列/侧翼脚本, 最后负载进程
steps = [
    ("停看门狗", "for p in $(pgrep -f '[w]atchdog'); do kill $p; done; true"),
    ("停水位调度器", "for p in $(pgrep -f '[a]gent_water_sched'); do kill $p; done; true"),
    ("停主队列与侧翼脚本", "for p in $(pgrep -f '[r]un_queue_all_v2'); do kill $p; done; for p in $(pgrep -f '[r]un_agent_side'); do kill $p; done; true"),
    ("停负载进程", "for p in $(pgrep -f '[a]gent_runner.py'); do kill $p; done; for p in $(pgrep -f '[t]ier_runner.py'); do kill $p; done; for p in $(pgrep -f '[p]erf_test.py'); do kill $p; done; true"),
]
for label, cmd in steps:
    run(label, cmd)

# 3. 二次确认: 若仍有残留则 kill -9
run("残留复查", "sleep 3; LEFT=$(ps -ef | grep -E '[a]gent_runner|[t]ier_runner|[a]gent_water_sched|[w]atchdog|[r]un_queue|[r]un_agent_side|[p]erf_test' | grep -v grep | awk '{print $2}'); if [ -n \"$LEFT\" ]; then echo killing-residual: $LEFT; for p in $LEFT; do kill -9 $p 2>/dev/null; done; sleep 2; fi; ps -ef | grep -E '[a]gent_runner|[t]ier_runner|[a]gent_water_sched|[w]atchdog|[r]un_queue|[r]un_agent_side|[p]erf_test' || echo ALL-STOPPED")

# 4. 数据安全检查: results 目录完好
run("数据完好性抽查", "ls /root/perftest/all_v2/results/ | head -40; echo ---; du -sh /root/perftest/all_v2/results 2>/dev/null")

cli.close()
print("DONE")
