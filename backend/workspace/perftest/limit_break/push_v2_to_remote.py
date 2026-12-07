"""推 V2 全部产物到压测机, 替换 V1.

推送内容:
  plans/*/S-*-LIMIT.json                 → /root/perftest/all_v2/plans/<MK>/
  runtime/tier_runner.py                 → /root/perftest/all_v2/bin/tier_runner.py
  runtime/grafana_embed.py               → /root/perftest/all_v2/bin/grafana_embed.py
  runtime/io_profiles.py                 → /root/perftest/all_v2/bin/io_profiles.py (保底, 已存在则跳过)
  runtime/adaptive_run.py                → /root/perftest/all_v2/bin/adaptive_run.py
  limit_break_run_v2.sh                  → /root/perftest/all_v2/bin/limit_break_run_v2.sh (chmod +x)
  monitor/.grafana_cred.json             → /root/perftest/monitor/.grafana_cred.json

幂等: md5 一致则跳过.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import ssh_client  # noqa: E402

R_PLANS = "/root/perftest/all_v2/plans"
R_BIN = "/root/perftest/all_v2/bin"
R_RESULTS = "/root/perftest/all_v2/results_limit_break"
GRAFANA_CRED_LOCAL = ROOT / "monitor" / ".grafana_cred.json"
GRAFANA_CRED_REMOTE = "/root/perftest/monitor/.grafana_cred.json"


def md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def push_if_diff(sftp, cli, local: Path, remote: str) -> str:
    local_bytes = local.read_bytes()
    lm = md5(local_bytes)
    _, out, _ = cli.exec_command(f"md5sum {remote} 2>/dev/null | awk '{{print $1}}'")
    rm = out.read().decode().strip()
    if lm == rm:
        return f"[skip] {remote} (md5 match)"
    # 确保父目录
    parent = "/".join(remote.split("/")[:-1])
    cli.exec_command(f"mkdir -p {parent}", timeout=10)[1].read()
    sftp.put(str(local), remote)
    return f"[push] {remote}  ({len(local_bytes)}B)"


def main():
    cli = ssh_client()
    sftp = cli.open_sftp()
    cli.exec_command(f"mkdir -p {R_BIN} {R_RESULTS}", timeout=10)[1].read()

    # 1) plan × 6
    for fp in sorted((HERE / "plans").glob("*/S-*-LIMIT.json")):
        mk = fp.parent.name
        cli.exec_command(f"mkdir -p {R_PLANS}/{mk}", timeout=10)[1].read()
        print(push_if_diff(sftp, cli, fp, f"{R_PLANS}/{mk}/{fp.name}"))

    # 2) runtime
    for name in ("tier_runner.py", "grafana_embed.py", "io_profiles.py", "adaptive_run.py"):
        lp = HERE / "runtime" / name
        if not lp.is_file():
            print(f"[!!] missing local {lp}")
            continue
        print(push_if_diff(sftp, cli, lp, f"{R_BIN}/{name}"))
        cli.exec_command(f"chmod +x {R_BIN}/{name}", timeout=10)[1].read()

    # 3) V2 shell
    print(push_if_diff(sftp, cli, HERE / "limit_break_run_v2.sh",
                        f"{R_BIN}/limit_break_run_v2.sh"))
    cli.exec_command(f"chmod +x {R_BIN}/limit_break_run_v2.sh", timeout=10)[1].read()

    # 4) grafana 凭据 — 压测机访问不到内网 Grafana, 凭据不应该留在压测机上.
    #    watcher 架构下凭据只需要本地副本, 这里清理远端残留.
    cli.exec_command(f"rm -f {GRAFANA_CRED_REMOTE}", timeout=10)[1].read()
    print(f"[clean] 远端 {GRAFANA_CRED_REMOTE} 移除 (watcher 模式不需要)")

    sftp.close()
    cli.close()
    print()
    print("[done] 远端 V2 就位. 起跑:")
    print("  ssh root@101.201.72.11")
    print("  nohup bash /root/perftest/all_v2/bin/limit_break_run_v2.sh \\")
    print("      > /root/perftest/all_v2/results_limit_break/_adaptive_run.out 2>&1 &")
    print()
    print("[本地同步启动 watcher] (压测机访问不到内网 Grafana):")
    print(f"  .venv/Scripts/python.exe {HERE / 'grafana_watcher.py'}")


if __name__ == "__main__":
    main()
