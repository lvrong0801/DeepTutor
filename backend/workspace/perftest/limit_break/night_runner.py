"""LIMIT_BREAK V2 整夜守护进程 — 等 driver 跑完 → 跑回链 → 数据完整性校验 → 标记收工.

每 3 分钟 ping 一次压测机 driver PID:
- 进程还在 → heartbeat log, 继续等
- 进程消失 / 检测到 _ABORTED → 视为"跑完", 立即跑回链:
    1) pull_limit_results.py --evalscope
    2) verify_raw_integrity.py
    3) fill_multi_key_shards.py
    4) 让 watcher 做最终扫一次 (抓遗漏 Grafana 嵌入)
    5) make_limit_panels.py --with-history
    6) verify_final_report.py (数据完整性审计 → 桌面 _NIGHT_AUDIT.md)
    7) patch_stage_limit_break.py (四阶段对比报告 v2 合并)

最后写 _NIGHT_DONE.md 标记完工 (含 exit code 摘要).
本进程 24h 超时保险丝退出.

用法:
    .venv/Scripts/python.exe night_runner.py                # 后台
    .venv/Scripts/python.exe night_runner.py --test-hooks   # 干跑回链一次 (不等 driver)
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import ssh_client, SUDO  # noqa: E402

PY = sys.executable
DRIVER_PID_FILE = None                          # 远端 _tonight_run.json 里取
R_RESULTS = "/root/perftest/all_v2/results_limit_break"
R_TONIGHT = f"{R_RESULTS}/_tonight_run.json"
R_ABORTED = f"{R_RESULTS}/_ABORTED"

LOG_FILE = HERE / "_night_runner.log"
DONE_FILE = HERE / "_NIGHT_DONE.md"
POLL_S = 180             # 3 分钟
TIMEOUT_S = 24 * 3600    # 24h 保险丝

DESKTOP_REPORT_DIR = Path("C:/Users/huawei/Desktop/water_30_50_70_90_report_20261108")


def log(msg: str) -> None:
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def sudo_read(cli, rp: str) -> str:
    _, out, _ = cli.exec_command(f"{SUDO} cat {rp} 2>/dev/null || true", timeout=30)
    return out.read().decode("utf-8", errors="replace")


def get_driver_pid(cli) -> int | None:
    raw = sudo_read(cli, R_TONIGHT)
    if raw.strip():
        try:
            d = json.loads(raw)
            pid = d.get("driver_pid")
            if pid:
                return int(pid)
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    # fallback: 直接 pgrep adaptive_run.py (jstoken 看不到 root 进程, 走 sudo)
    _, out, _ = cli.exec_command(
        f"{SUDO} pgrep -f 'adaptive_run.py' | head -1 || true", timeout=15)
    txt = out.read().decode().strip()
    if txt.isdigit():
        return int(txt)
    return None


def driver_alive(cli, pid: int) -> tuple[bool, str]:
    """(alive, info). info 是 etime/cmd 简要."""
    _, out, _ = cli.exec_command(
        f"{SUDO} ps -p {pid} -o etime=,stat=,cmd= 2>/dev/null || echo GONE", timeout=15)
    txt = out.read().decode().strip()
    if "GONE" in txt or not txt:
        return False, "gone"
    return True, txt[:200]


def aborted_exists(cli) -> tuple[bool, str]:
    _, out, _ = cli.exec_command(f"{SUDO} ls {R_ABORTED} 2>/dev/null || echo NO", timeout=15)
    if "_ABORTED" in out.read().decode():
        content = sudo_read(cli, R_ABORTED)
        return True, content
    return False, ""


def run_step(label: str, cmd: list[str], cwd: Path) -> tuple[int, str]:
    """跑一步回链命令, 返回 (rc, stdout+stderr tail)."""
    log(f"  → {label}: {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=1800)
        out = (proc.stdout or "") + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired:
        log(f"  ✗ {label} TIMEOUT (30min)")
        return 124, "TIMEOUT"
    except Exception as e:
        log(f"  ✗ {label} EXC {type(e).__name__}: {e}")
        return 1, f"EXC: {e}"
    tail = out.splitlines()[-30:]
    log(f"  {'✓' if proc.returncode == 0 else '✗'} {label} rc={proc.returncode}")
    for ln in tail[:8]:
        log(f"      | {ln}")
    return proc.returncode, out


def run_pipeline() -> dict:
    """回链 7 步, 返回 {step: rc}"""
    rcs = {}
    # 1) pull (sftp cat)
    rcs["pull"] = run_step("pull_limit_results --evalscope",
                            [PY, "pull_limit_results.py", "--evalscope"], HERE)[0]
    # 2) verify integrity (IGN 容错)
    rcs["verify_raw"] = run_step("verify_raw_integrity",
                                  [PY, "verify_raw_integrity.py"], HERE)[0]
    # 3) fill multi-key
    rcs["fill_multi"] = run_step("fill_multi_key_shards",
                                  [PY, "fill_multi_key_shards.py"], HERE)[0]
    # 4) watcher 一次清尾
    rcs["watcher_sweep"] = run_step("grafana_watcher final --once",
                                     [PY, "grafana_watcher.py", "--once"], HERE)[0]
    # 5) make panels
    rcs["panels"] = run_step("make_limit_panels --with-history",
                              [PY, "make_limit_panels.py", "--with-history"], HERE)[0]
    # 6) patch stage
    rcs["patch_stage"] = run_step("patch_stage_limit_break",
                                   [PY, "patch_stage_limit_break.py"], HERE)[0]
    # 7) verify final (含 evalscope 文件齐) — 最严
    rcs["verify_final"] = run_step("verify_final_report",
                                    [PY, "verify_final_report.py"], HERE)[0]
    return rcs


def write_done(rcs: dict, summary: str) -> None:
    status = "✅" if all(rc == 0 for rc in rcs.values()) else ("⚠️" if any(rc == 0 for rc in rcs.values()) else "❌")
    with open(DONE_FILE, "w", encoding="utf-8") as f:
        f.write(f"# LIMIT_BREAK V2 整夜跑批收工\n\n")
        f.write(f"- 收工时刻: {time.strftime('%F %T')}\n")
        f.write(f"- 总体状态: {status}\n")
        f.write(f"- 摘要: {summary}\n\n")
        f.write(f"## 回链各步退出码\n\n| 步骤 | rc |\n|---|---|\n")
        for k, v in rcs.items():
            mark = "✅" if v == 0 else ("⚠️" if v in (0, 2) else "❌")
            f.write(f"| {k} | {mark} {v} |\n")
        f.write(f"\n## 报告入口\n\n")
        f.write(f"- 主报告: `Desktop/water_30_50_70_90_report_20261108/limit_break_panels_all.html`\n")
        f.write(f"- 数据审计: `Desktop/water_30_50_70_90_report_20261108/_NIGHT_AUDIT.md`\n")
    log(f"写入完工标记: {DONE_FILE}")


def main() -> None:
    test_hooks = "--test-hooks" in sys.argv
    log("=" * 60)
    log(f"night_runner 起  poll={POLL_S}s  timeout={TIMEOUT_S}s  test_hooks={test_hooks}")
    log("=" * 60)

    if test_hooks:
        log("[test-hooks] 跳过等待, 直接跑回链")
        rcs = run_pipeline()
        write_done(rcs, "test-hooks 干跑")
        return

    t_start = time.time()
    state = "wait-for-driver"     # wait-for-driver → wait-for-death → done
    last_heartbeat_log = 0
    while True:
        if time.time() - t_start > TIMEOUT_S:
            log(f"!!! TIMEOUT ({TIMEOUT_S}s) 退出")
            write_done({"timeout": 124}, "保险丝熔断")
            return
        try:
            cli = ssh_client(timeout=15)
        except Exception as e:
            log(f"  [ssh-fail] {type(e).__name__}: {e}, 60s 后重试")
            time.sleep(60)
            continue
        try:
            pid = get_driver_pid(cli)
            if pid is None:
                now = time.time()
                if now - last_heartbeat_log > 300:
                    log(f"  [warn] driver PID 找不到 (空了 ~{int(now-t_start)}s), 120s 后重试")
                    last_heartbeat_log = now
                time.sleep(120)
                continue
            alive, info = driver_alive(cli, pid)
            aborted, abinfo = aborted_exists(cli)
            if aborted:
                log(f"  [ALERT] _ABORTED 检测到, driver 已停:\n{abinfo[:200]}")
                log("  → 启动回链")
                rcs = run_pipeline()
                write_done(rcs, f"ABORT 触发 (driver PID={pid})")
                return
            if not alive:
                log(f"  [DONE] driver PID={pid} 已退出 ({info}), 启动回链")
                rcs = run_pipeline()
                write_done(rcs, f"driver PID={pid} 自然退出 / 全 stuck 收工")
                return
            # alive & not aborted: heartbeat
            now = time.time()
            if now - last_heartbeat_log > 600:  # 10min 才一条
                log(f"  heartbeat: driver PID={pid} etime={info}")
                # 顺便把当前跑哪一档打到 log
                _, out, _ = cli.exec_command(
                    f"{SUDO} grep -E '\\[tier\\]|\\[STUCK\\]|\\[ABORT\\]' {R_RESULTS}/_adaptive_run.out | tail -5",
                    timeout=15)
                for ln in out.read().decode().splitlines():
                    log(f"      | {ln.strip()}")
                last_heartbeat_log = now
            time.sleep(POLL_S)
        finally:
            cli.close()


if __name__ == "__main__":
    main()
