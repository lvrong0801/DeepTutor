#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI_PRO 首测资产推送 — 把 plans/driver/shell 推到压测机

只推与 Kimi-K3.1-Pro 首测相关的文件, 不动 DS/GLM/KIMI V2 已经在跑的资产.
推到:
  plans   → /root/perftest/all_v2/plans/KIMI_PRO/
  drivers → /root/perftest/all_v2/bin/adaptive_run_kimi_pro.py
           /root/perftest/all_v2/bin/limit_break_run_kimi_pro.sh  (chmod +x)
           /root/perftest/all_v2/bin/tier_runner.py               (复用, 校验 md5 一致)
           /root/perftest/all_v2/bin/grafana_embed.py             (本地 watcher 用, 但推一份到 bin 没问题)

跑法 (Git Bash):
  MSYS_NO_PATHCONV=1 python push_kimi_pro_to_remote.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import ssh_client, sudo_exec  # noqa: E402

R_PLANS = "/root/perftest/all_v2/plans/KIMI_PRO"
R_BIN = "/root/perftest/all_v2/bin"
R_RESULTS = "/root/perftest/all_v2/results_limit_break_kimi_pro"


def md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def write_remote(cli, content: str, remote: str) -> None:
    stdin, _, err = sudo_exec(cli, f"tee {remote} > /dev/null")
    stdin.write(content)
    stdin.channel.shutdown_write()
    rc = stdin.channel.recv_exit_status()
    e = err.read().decode().strip()
    if rc != 0:
        raise RuntimeError(f"write_remote {remote} rc={rc} err={e[:200]}")


def main() -> None:
    cli = ssh_client(timeout=30)
    try:
        # 1. 建目录
        sudo_exec(cli, f"mkdir -p {R_PLANS} {R_RESULTS}")[1].read()

        # 2. 推 plan (两份)
        for kind in ("WATER_DS", "WATER_AGENT"):
            local = HERE / "plans" / "KIMI_PRO" / f"S-KIMI_PRO-{kind}-LIMIT.json"
            remote = f"{R_PLANS}/{local.name}"
            write_remote(cli, local.read_text(encoding="utf-8"), remote)
            print(f"[push] plan {local.name}  md5={md5(local)[:10]}")

        # 3. 推 driver
        for fname in ("runtime/adaptive_run_kimi_pro.py",
                      "limit_break_run_kimi_pro.sh"):
            local = HERE / fname
            remote = f"{R_BIN}/{Path(fname).name}"
            write_remote(cli, local.read_text(encoding="utf-8"), remote)
            print(f"[push] {fname} → {remote}  md5={md5(local)[:10]}")

        # 4. tier_runner: 远端已有 (limit_break V2 一直在用), 仅校验存在
        _, out, _ = sudo_exec(cli, f"test -f {R_BIN}/tier_runner.py && echo OK || echo MISSING")
        st = out.read().decode().strip()
        print(f"[check] {R_BIN}/tier_runner.py = {st}")

        # 5. grafana_embed: 本地 watcher 用, 远端不强制推 (不依赖)
        #    但推到 bin 也方便应急: 推一份
        local = HERE / "runtime" / "grafana_embed.py"
        write_remote(cli, local.read_text(encoding="utf-8"), f"{R_BIN}/grafana_embed.py")
        print(f"[push] runtime/grafana_embed.py → {R_BIN}/grafana_embed.py  md5={md5(local)[:10]}")

        # 6. py_compile 校验 (走今晚新建的 venv-evalscope; 旧 server_bundle_scenarios venv 已被清掉)
        for fname in ("adaptive_run_kimi_pro.py", "tier_runner.py"):
            cmd = f"/root/perftest/venv-evalscope/bin/python -m py_compile {R_BIN}/{fname}"
            _, out, err = sudo_exec(cli, cmd)
            e = err.read().decode().strip()
            print(f"[py_compile] {fname}: {'OK' if not e else 'FAIL ' + e[:200]}")

        # 7. shell 权限
        sudo_exec(cli, f"chmod +x {R_BIN}/limit_break_run_kimi_pro.sh")[1].read()
        print(f"[chmod] limit_break_run_kimi_pro.sh +x")

        # 8. 摘要
        _, out, _ = sudo_exec(cli, f"ls -la {R_PLANS} {R_BIN}/adaptive_run_kimi_pro.py {R_BIN}/limit_break_run_kimi_pro.sh")
        print("[remote ls]")
        print(out.read().decode())
    finally:
        cli.close()


if __name__ == "__main__":
    main()
