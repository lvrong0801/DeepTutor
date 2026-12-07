# -*- coding: utf-8 -*-
"""Watcher: poll remote until KIMI agent water sched DONE and DS+GLM finished."""
import time, sys
import ssh_manage

DEADLINE = time.time() + 3 * 3600  # 3h cap

def poll():
    ssh = ssh_manage.connect()
    i, o, e = ssh.exec_command(
        "echo KIMI_DONE=$(grep -c 'AGENT WATER KIMI SCHED DONE' /root/perftest/all_v2/agent_water_kimi.out 2>/dev/null); "
        "ps aux | grep [a]gent_water | grep -v bash | wc -l; "
        "tail -1 /root/perftest/all_v2/agent_water_kimi.out 2>/dev/null; "
        "tail -1 /root/perftest/all_v2/agent_water_ds_glm.out 2>/dev/null; "
        "ls /root/perftest/all_v2/results/S-DS-WATER_AGENT/ /root/perftest/all_v2/results/S-KIMI-WATER_AGENT/ 2>/dev/null"
    )
    out = o.read().decode(errors="replace")
    ssh.close()
    return out

while time.time() < DEADLINE:
    try:
        out = poll()
    except Exception as ex:
        print(time.strftime("%H:%M:%S"), "POLL ERR", ex, flush=True)
        time.sleep(60)
        continue
    lines = out.strip().splitlines()
    kimi_done = ""
    procs = "?"
    for ln in lines:
        if ln.startswith("KIMI_DONE="):
            kimi_done = ln.split("=", 1)[1]
        elif ln.strip().isdigit():
            procs = ln.strip()
    print(time.strftime("%H:%M:%S"), "kimi_done=%s procs=%s" % (kimi_done, procs), "|", " || ".join(lines[2:])[:300], flush=True)
    if kimi_done not in ("", "0") and procs == "0":
        print("ALL_DONE", flush=True)
        sys.exit(0)
    time.sleep(120)
print("TIMEOUT", flush=True)
sys.exit(1)
