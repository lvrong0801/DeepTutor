"""今晚起跑前 1/4: 健康检查 + md5 复核 + 起 driver + 写 _tonight_run.json.
推此脚本到压测机 /tmp, 但 md5 校验必须本地比对 — 还是从本地跑."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # limit_break/
ROOT = HERE.parent                              # perftest/
sys.path.insert(0, str(ROOT))
from creds import ssh_client  # noqa: E402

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


def md5_local(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def md5_remote(cli, rp: str) -> str:
    _, out, _ = cli.exec_command(f"md5sum {rp}", timeout=15)
    return out.read().decode().split()[0]


def main() -> None:
    cli = ssh_client(timeout=15)
    sftp = cli.open_sftp()

    print("=" * 60)
    print("[1] 健康检查")
    print("=" * 60)

    # 无 _ABORTED
    _, out, _ = cli.exec_command(f"ls {R_RESULTS}/_ABORTED 2>/dev/null || echo CLEAN", timeout=10)
    aborted = out.read().decode().strip()
    print(f"  _ABORTED: {aborted}")
    if "_ABORTED" in aborted and "CLEAN" not in aborted:
        print("  [FATAL] 上次 ABORT 未重置, 须先 rm _ABORTED")
        sys.exit(2)

    # 旧 state 备份
    _, out, _ = cli.exec_command(
        f"if [ -f {R_RESULTS}/_adaptive_state.json ]; then mv {R_RESULTS}/_adaptive_state.json "
        f"{R_RESULTS}/_adaptive_state.json.bak_$(date +%s); echo MOVED; else echo NO_STATE; fi",
        timeout=10)
    print(f"  state 处理: {out.read().decode().strip()}")

    # 无旧 driver
    _, out, _ = cli.exec_command("pgrep -fa adaptive_run.py || echo NO_DRIVER", timeout=10)
    drv = out.read().decode().strip()
    print(f"  driver 进程: {drv}")
    if "NO_DRIVER" not in drv:
        print("  [FATAL] adaptive_run 已在跑")
        sys.exit(3)

    # 6 plan md5
    print("  6 plan md5 校验:")
    all_ok = True
    for mk, fn in PLANS:
        lp = HERE / "plans" / mk / fn
        rp = f"{R_PLANS}/{mk}/{fn}"
        lm = md5_local(lp)
        rm = md5_remote(cli, rp)
        ok = lm == rm
        all_ok = all_ok and ok
        print(f"    [{'OK ' if ok else 'MISMATCH'}] {mk}/{fn} {lm[:8]} {'==' if ok else '!='} {rm[:8]}")
    if not all_ok:
        print("  [FATAL] plan md5 不一致, 先 push_v2_to_remote.py")
        sys.exit(4)

    # ── [2] 起 driver ──
    print()
    print("=" * 60)
    print("[2] 起压测机 driver")
    print("=" * 60)
    # 即写 _tonight_run 占位, 再 nohup; setsid 防 ssh 断
    cmd = (
        f"cd {R_BIN} && "
        f"nohup setsid bash limit_break_run_v2.sh "
        f"> {R_RESULTS}/_adaptive_run.out 2>&1 < /dev/null & "
        f"echo $!"
    )
    _, out, err = cli.exec_command(cmd, timeout=15)
    driver_pid = out.read().decode().strip()
    err_s = err.read().decode().strip()
    print(f"  driver PID: {driver_pid}")
    if err_s:
        print(f"  stderr: {err_s}")
    if not driver_pid.isdigit():
        print("  [FATAL] 起 driver 失败")
        sys.exit(5)
    time.sleep(3)
    # 验证起来了
    _, out, _ = cli.exec_command(f"ps -p {driver_pid} -o pid,cmd 2>/dev/null || echo GONE", timeout=10)
    print(f"  3s 后状态: {out.read().decode().strip()}")
    # 看 log 头几行
    _, out, _ = cli.exec_command(f"head -10 {R_RESULTS}/_adaptive_run.out 2>/dev/null || echo no-log-yet", timeout=10)
    log_head = out.read().decode().strip()
    print(f"  log head:")
    for line in log_head.splitlines()[:6]:
        print(f"    {line}")

    # ── [3] 写 _tonight_run.json (远端, watcher PID 之后由本地补) ──
    print()
    print("=" * 60)
    print("[3] 写 _tonight_run.json")
    print("=" * 60)
    run_meta = {
        "driver_pid": int(driver_pid),
        "driver_started_at": time.strftime("%F %T"),
        "driver_epoch": time.time(),
        "by": "workbuddy-agent",
        "watcher_local_pid": None,  # 本地 watcher 起来后本地补
        "plans_count": len(PLANS),
        "abort_threshold": {"error_rate": 80.0, "ttft_p99_ms": 60000.0},
    }
    tmp = f"/tmp/_tonight_run_{int(time.time())}.json"
    with sftp.open(tmp, "w") as f:
        f.write(json.dumps(run_meta, ensure_ascii=False, indent=1))
    cli.exec_command(f"mv {tmp} {R_RESULTS}/_tonight_run.json", timeout=10)
    print(f"  wrote {R_RESULTS}/_tonight_run.json")

    sftp.close()
    cli.close()
    print()
    print(f"[PASS] driver PID={driver_pid} 起跑完成")
    print(f"下一步: 本地后台起 grafana_watcher")


if __name__ == "__main__":
    main()
