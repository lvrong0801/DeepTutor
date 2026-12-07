"""今晚 LIMIT_BREAK V2 起跑 (jstoken + sudo 通道).
4 步: 健康检查 → md5 复核 → sudo nohup 起 adaptive_run → 本地 watcher 备用指令.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import ssh_client, SUDO  # noqa: E402

R_RESULTS = "/root/perftest/all_v2/results_limit_break"
R_BIN = "/root/perftest/all_v2/bin"
R_PLANS = "/root/perftest/all_v2/plans"

PLANS = [
    ("DS", "S-DS-WATER_DS-LIMIT.json"),
    ("DS", "S-DS-WATER_AGENT-LIMIT.json"),
    ("GLM", "S-GLM-WATER_DS-LIMIT.json"),
    ("GLM", "S-GLM-WATER_AGENT-LIMIT.json"),
    ("KIMI", "S-KIMI-WATER_DS-LIMIT.json"),
    ("KIMI", "S-KIMI-WATER_AGENT-LIMIT.json"),
]


def sudo(cli, cmd: str, timeout: int = 30) -> str:
    _, out, err = cli.exec_command(f"{SUDO} {cmd}", timeout=timeout)
    o, e = out.read().decode().strip(), err.read().decode().strip()
    if e and "sudo" not in e.lower():
        print(f"  [stderr] {e[:200]}")
    return o


def md5_local(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def md5_remote(cli, rp: str) -> str:
    out = sudo(cli, f"md5sum {rp}", timeout=15)
    return out.split()[0]


def ssh_exec_raw(cli, cmd: str, timeout: int = 30) -> str:
    """不走 sudo, 直接跑 (用于查询本进程/nohup 写 PID 等)"""
    _, out, _ = cli.exec_command(cmd, timeout=timeout)
    return out.read().decode().strip()


def main() -> None:
    cli = ssh_client(timeout=15)

    print("=" * 60)
    print("[1] 健康检查 + md5 复核")
    print("=" * 60)
    aborted = sudo(cli, f"ls {R_RESULTS}/_ABORTED 2>/dev/null || echo CLEAN")
    print(f"  _ABORTED: {aborted}")
    if "_ABORTED" in aborted and "CLEAN" not in aborted:
        print("  [FATAL] 上次 ABORT 未重置")
        sys.exit(2)

    # 真 driver 进程 (自适应 pgrep 不要算自己)
    sudo(cli, "true")  # warm
    raw = ssh_exec_raw(cli, f"{SUDO} pgrep -af adaptive_run.py | grep -v 'pgrep\\|sudo\\|bash -c' || true", timeout=15)
    print(f"  driver in-flight: {raw or '(none)'}")

    # md5 复核
    all_ok = True
    for mk, fn in PLANS:
        lp = HERE / "plans" / mk / fn
        rp = f"{R_PLANS}/{mk}/{fn}"
        lm = md5_local(lp)
        rm = md5_remote(cli, rp)
        ok = lm == rm
        all_ok = all_ok and ok
        print(f"  [{'OK ' if ok else 'MISMATCH'}] {mk}/{fn}  {lm[:8]} {'==' if ok else '!='} {rm[:8]}")
    if not all_ok:
        print("  [FATAL] plan md5 不一致")
        sys.exit(4)

    print()
    print("=" * 60)
    print("[2] sudo nohup 起 adaptive_run driver")
    print("=" * 60)
    # 用 sh -c 包一层 + $$ 拿 background process pid
    cmd = (
        f"{SUDO} sh -c '"
        f"cd {R_BIN} && "
        f"nohup setsid bash limit_break_run_v2.sh "
        f"> {R_RESULTS}/_adaptive_run.out 2>&1 < /dev/null & "
        f"echo $!"
        f"'"
    )
    _, out, err = cli.exec_command(cmd, timeout=20)
    driver_pid = out.read().decode().strip().splitlines()[-1]
    err_s = err.read().decode().strip()
    print(f"  driver PID: {driver_pid}")
    if err_s and "sudo" not in err_s.lower():
        print(f"  stderr: {err_s[:300]}")
    if not driver_pid.isdigit():
        print(f"  [FATAL] 起 driver 失败, stdout={driver_pid!r}")
        sys.exit(5)
    time.sleep(4)
    # 验证起来了
    alive = sudo(cli, f"ps -p {driver_pid} -o pid,etime,cmd --no-headers 2>/dev/null || echo GONE", timeout=15)
    print(f"  4s 后状态: {alive[:200]}")

    # 首几行 log
    print()
    print("=" * 60)
    print("[3] log 头部 (前 12 行)")
    print("=" * 60)
    log_head = sudo(cli, f"head -12 {R_RESULTS}/_adaptive_run.out 2>/dev/null || echo no-log", timeout=15)
    print(log_head)

    # 写 _tonight_run.json (远端, root 拥有)
    print()
    print("=" * 60)
    print("[4] 写 _tonight_run.json")
    print("=" * 60)
    run_meta = {
        "driver_pid": int(driver_pid),
        "driver_started_at": time.strftime("%F %T"),
        "driver_epoch": time.time(),
        "by": "workbuddy-agent via jstoken+sudo",
        "watcher_local_pid": None,
        "plans_count": len(PLANS),
        "abort_threshold": {"error_rate": 80.0, "ttft_p99_ms": 60000.0},
        "ssh_user": "jstoken",
        "elevation": "sudo -n",
    }
    meta_json = json.dumps(run_meta, ensure_ascii=False, indent=1)
    # 用 sudo tee 写入 /root/...
    _, _, err = cli.exec_command(
        f"echo {json.dumps(meta_json)} | {SUDO} tee {R_RESULTS}/_tonight_run.json > /dev/null",
        timeout=15)
    e = err.read().decode().strip()
    if e:
        print(f"  stderr: {e[:200]}")
    print(f"  wrote {R_RESULTS}/_tonight_run.json")

    print()
    print("=" * 60)
    print(f"[DONE] driver PID={driver_pid} 起跑完成")
    print(f"日志: sudo tail -f {R_RESULTS}/_adaptive_run.out")
    print(f"kill: sudo kill {driver_pid}   # 或 sudo kill -9")
    print("=" * 60)
    cli.close()


if __name__ == "__main__":
    main()
