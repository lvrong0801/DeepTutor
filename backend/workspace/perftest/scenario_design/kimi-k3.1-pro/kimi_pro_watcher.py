#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI_PRO 20 场景压测看门狗

每 30 分钟跑一次:
  1. SSH 到压测机, 检查 runner 进程是否存活
  2. 解析 kimi_pro_queue.log 拿到当前 PLAN 档位进度
  3. 数 c*.json/agent_c*.json 完成数
  4. 写心跳到 %USERPROFILE%/Desktop/kimi_pro_watcher_heartbeat.log
  5. 跑完(进程退出 + fails.json 落地)发总结

红线(perftest 红线 4): 不凭运行时长判死, 只看 PID + 日志心跳 + 当前档位.
"""
from __future__ import annotations

import os
import re
import sys
import time
import json
import paramiko
from datetime import datetime

# creds.py 在 perftest 根, kimi_pro_watcher.py 在 scenario_design/kimi-k3.1-pro/
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
import creds

HB_LOG = os.path.expandvars(r"%USERPROFILE%\Desktop\kimi_pro_watcher_heartbeat.log")
SUMMARY_LOG = os.path.expandvars(r"%USERPROFILE%\Desktop\kimi_pro_watcher_summary.md")

# 20 个 KIMI_PRO 场景 (按 kimi_pro_runner.py 的 ORDER)
SCEN_ORDER = [
    ("S-KIMI_PRO-BASELINE", "sweep", [1]),
    ("S-KIMI_PRO-WARMUP", "sweep", [4]),
    ("S-KIMI_PRO-TTFT_GRID_SHORT", "sweep", [16, 64, 128]),
    ("S-KIMI_PRO-TTFT_GRID_LONG", "sweep", [16, 64, 128]),
    ("S-KIMI_PRO-LONGTEXT", "sweep", [4, 8]),
    ("S-KIMI_PRO-GEN_1K_1K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_2K_2K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_4K_4K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_8K_1K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_16K_1K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_32K_1K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_64K_1K", "sweep", [1, 4, 8, 16, 32, 64, 96, 128]),
    ("S-KIMI_PRO-GEN_128K_1K", "sweep", [1, 2, 4]),
    ("S-KIMI_PRO-SOAK", "sweep", [128]),
    ("S-KIMI_PRO-MIXED", "mixed", []),
    ("S-KIMI_PRO-WATER_DS", "sweep", [38, 90, 115]),
    ("S-KIMI_PRO-WATER_AGENT", "agent", [38, 90, 115]),
    ("S-KIMI_PRO-BURST", "burst", []),
    ("S-KIMI_PRO-PREFIX_CACHE", "prefix_cache", []),
    ("S-KIMI_PRO-CHOKE", "choke", []),
]
TOTAL_TIERS = sum(len(t) for _, _, t in SCEN_ORDER) + 3  # +3 for burst/mixed/prefix_cache (各自一次性 json)
# CHOKE 也由 choke_runner 自决档数, 算 1 个标记
TOTAL_TIERS += 1  # choke


def log(*a):
    line = f"[{datetime.now().strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        with open(HB_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def ssh_connect():
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(creds.SSH_HOST, username=creds.SSH_USER, password=creds.SSH_PASS, timeout=15)
    return cli


def run(cli, cmd, tout=20):
    i, o, e = cli.exec_command(cmd, timeout=tout)
    return o.read().decode("utf-8", "replace").strip() + e.read().decode("utf-8", "replace").strip()


def check_progress():
    cli = ssh_connect()
    try:
        # 1. runner pid
        pid_out = run(cli, "pgrep -af kimi_pro_runner.py || true")
        runner_alive = "kimi_pro_runner.py" in pid_out and "pgrep" not in pid_out.split("kimi_pro_runner.py")[0][-15:]
        # 也看 tier_runner (说明正在跑档)
        tier_out = run(cli, "pgrep -af tier_runner.py || true")

        # 2. queue.log 当前在跑哪个
        log_tail = run(cli, "sudo -n tail -200 /root/perftest/all_v2/results_kimi_pro_v2/kimi_pro_queue.log 2>/dev/null")
        current_plan = None
        current_tier = None
        # 找当前在跑的 plan (最近一个 PLAN START)
        for line in reversed(log_tail.splitlines()):
            m = re.search(r"PLAN START (\S+)", line)
            if m:
                current_plan = m.group(1)
                break
        # 在 PLAN START 之后(同一 plan 段内) 找最后一个 -> c=N start 但没匹配的 <- c=N rc=
        if current_plan:
            plan_start_idx = log_tail.rfind(f"PLAN START {current_plan}")
            plan_section = log_tail[plan_start_idx:] if plan_start_idx >= 0 else ""
            starts = re.findall(rf"-> {re.escape(current_plan)}(?: agent)? c=(\d+) start", plan_section)
            dones = re.findall(rf"<- {re.escape(current_plan)}(?: agent)? c=(\d+) rc=", plan_section)
            running = [c for c in starts if c not in dones]
            if running:
                current_tier = running[-1]
        # 关注 PLAN END (上一档刚 done)
        last_done = None
        for line in reversed(log_tail.splitlines()):
            m = re.search(rf"<- (S-\S+) (?:agent )?c=(\d+) rc=(\-?\d+) 用时 (\d+)s", line)
            if m:
                last_done = (m.group(1), m.group(2), m.group(3), m.group(4))
                break

        # 3. 数 results 完成数
        json_files = run(cli, "sudo -n find /root/perftest/all_v2/results_kimi_pro_v2 -maxdepth 2 -name \"c*.json\" -o -name \"agent_c*.json\" -o -name \"burst.json\" -o -name \"mixed.json\" -o -name \"prefix_cache.json\" -o -name \"choke.json\" 2>/dev/null | sort")
        files = [f for f in json_files.splitlines() if f.strip()]
        done_count = len(files)

        # 4. fails.json
        fails_raw = run(cli, "sudo -n cat /root/perftest/all_v2/results_kimi_pro_v2/kimi_pro_queue.fails.json 2>/dev/null || echo \"[]\"")
        try:
            fails = json.loads(fails_raw) if fails_raw.strip() else []
        except Exception:
            fails = []

        # 5. 磁盘
        df_out = run(cli, "df -h /root | tail -1 | awk '{print $3\"/\"$2\" used \"$5\" \"$4\" free\"}'")

        return {
            "runner_alive": runner_alive,
            "tier_pid": tier_out.strip() or None,
            "current_plan": current_plan,
            "current_tier": current_tier,
            "last_done": last_done,
            "done_count": done_count,
            "total_tiers": TOTAL_TIERS,
            "fails_n": len(fails),
            "fails_last3": [f"plan={os.path.basename(f.get('plan','?'))} tier={f.get('tier')} err={f.get('err','')[:40]}" for f in fails[-3:]],
            "disk": df_out,
        }
    finally:
        cli.close()


def tick(n):
    log(f"=== tick {n} ===")
    try:
        s = check_progress()
    except Exception as e:
        log(f"  !! check_progress EXC: {e}")
        return False
    alive_mark = "ALIVE" if s["runner_alive"] else "EXITED"
    log(f"  runner: {alive_mark}   tier_pid: {s['tier_pid'] or '-'}")
    log(f"  当前档位: plan={s['current_plan']}  c={s['current_tier']}")
    if s["last_done"]:
        log(f"  最近完成: {s['last_done'][0]} c={s['last_done'][1]} rc={s['last_done'][2]} 用时{s['last_done'][3]}s")
    log(f"  进度: {s['done_count']} / {s['total_tiers']} ({100*s['done_count']/max(1,s['total_tiers']):.1f}%)")
    log(f"  失败: {s['fails_n']} 项{('  最近: '+ ' / '.join(s['fails_last3'])) if s['fails_last3'] else ''}")
    log(f"  磁盘: {s['disk']}")

    done = not s["runner_alive"] and s["done_count"] >= s["total_tiers"] - 1  # 一档 fallthrough 容忍
    if done:
        log(f"  ** 队列完成! 进程退出 + 完成数 {s['done_count']}/{s['total_tiers']} **")
        write_summary(s)
        return True
    if not s["runner_alive"]:
        log(f"  !! runner 已退出但完成度不够, 提前终止 watcher")
        write_summary(s)
        return True
    return False


def write_summary(s):
    try:
        with open(SUMMARY_LOG, "w", encoding="utf-8") as f:
            f.write("# KIMI_PRO 20 场景压测收尾摘要\n\n")
            f.write(f"- 时间: {datetime.now().strftime('%F %T')}\n")
            f.write(f"- 完成档位: {s['done_count']}/{s['total_tiers']}\n")
            f.write(f"- 失败: {s['fails_n']} 项\n")
            if s["fails_last3"]:
                f.write(f"- 最近失败: {'; '.join(s['fails_last3'])}\n")
            f.write(f"- 磁盘: {s['disk']}\n")
    except Exception as e:
        log(f"  !! write_summary EXC: {e}")


def main():
    log("=== KIMI_PRO WATCHER START ===  interval=30min")
    n = 0
    while True:
        n += 1
        try:
            done = tick(n)
        except Exception as e:
            log(f"  !! tick EXC: {e}")
            done = False
        if done:
            log(f"=== WATCHER EXIT (完成) ===")
            break
        # 30 min
        for _ in range(30 * 6):
            time.sleep(10)


if __name__ == "__main__":
    main()
