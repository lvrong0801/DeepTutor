# -*- coding: utf-8 -*-
"""单发提醒器: 等待生产 manifest 出现第 N+1 个 END,然后带详情退出(触发 task-notification 由我转达).
用法: python next_end_notifier.py <已处理END数>
"""
import sys
import time

import paramiko

N = int(sys.argv[1]) if len(sys.argv) > 1 else 0
cli_args = ("101.201.72.11", "root", "Gjsl@gjsl2024")


def read_manifest():
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(*cli_args[:1], username=cli_args[1], password=cli_args[2], timeout=20)
    _, o, _ = cli.exec_command(
        "grep -E 'WT-(START|END|RESTART|REEND)' "
        "/root/perftest/server_bundle_scenarios/run_manifest_prod_20261102.txt", timeout=30)
    txt = o.read().decode("utf-8", "replace")
    cli.close()
    return [l for l in txt.splitlines() if l.strip()]


def main():
    baseline = N
    deadline = time.time() + 3 * 3600
    while time.time() < deadline:
        lines = read_manifest()
        ends = [l for l in lines if ("WT-END" in l or "WT-REEND" in l)]
        if len(ends) > baseline:
            latest = ends[-1]
            running = next((l for l in reversed(lines) if ("WT-START" in l or "WT-RESTART" in l)), "")
            print("NEW_END::" + latest, flush=True)
            print("CURRENT_RUNNING::" + (running if running and running != latest else "(暂无,队列可能收官)"), flush=True)
            return
        time.sleep(20)
    print("TIMEOUT::3h 无新结束事件", flush=True)


if __name__ == "__main__":
    main()
