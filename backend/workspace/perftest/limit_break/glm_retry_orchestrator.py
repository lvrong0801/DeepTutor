"""GLM 复测编排器 — 等今晚主 driver 全跑完后, 自动起 GLM 专项复测

不打乱当前进度:
- 监听主 driver → 等死 (S-KIMI-WATER_AGENT 收尾)
- 从 _adaptive_state.json 抽 S-GLM-WATER_AGENT-LIMIT 错误档 (error_rate > 5%)
- make_glm_retry_plans --agent-tiers 生成 AGENT retry plan
- 把 2 个 retry plan 推到压测机 /root/perftest/all_v2/plans/GLM_RETRY/  (独立目录, 不影响 MODEL_ORDER)
- 起独立 glm_retry_driver (不复用 adaptive_run, 用单 sid 顺序 tier_runner 即可)

用法:
  python glm_retry_orchestrator.py --wait       # 阻塞等主 driver 死, 然后跑
  python glm_retry_orchestrator.py --now        # 假设主 driver 已死, 立即跑
  python glm_retry_orchestrator.py --plan-only  # 只本地生 plan
"""
from __future__ import annotations
import json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client, SUDO

REMOTE_PLANS = "/root/perftest/all_v2/plans"
REMOTE_BIN = "/root/perftest/all_v2/bin"
REMOTE_RESULTS = "/root/perftest/all_v2/results_limit_break"
REMOTE_STATE = f"{REMOTE_RESULTS}/_adaptive_state.json"
REMOTE_RETRY_PLAN_DIR = f"{REMOTE_PLANS}/GLM_RETRY"   # 独立目录, 不影响 MODEL_ORDER
REMOTE_RETRY_LOG = f"{REMOTE_RESULTS}/_glm_retry.log"

POLL_S = 60
TIMEOUT_S = 3600 * 8


def log(msg: str) -> None:
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)


def sudo_read(cli, rp: str) -> str:
    si, so, se = cli.exec_command(f"{SUDO} cat {rp}", timeout=30)
    return so.read().decode(errors="replace")


def sudo_write(cli, rp: str, content: str) -> None:
    import base64
    b64 = base64.b64encode(content.encode()).decode()
    cmd = f"{SUDO} bash -c 'echo {b64} | base64 -d > {rp}'"
    si, so, se = cli.exec_command(cmd, timeout=30)
    err = se.read().decode(errors="replace")
    if err:
        raise RuntimeError(f"sudo_write {rp}: {err}")


def _real_pids(cli, pattern: str) -> list[int]:
    """返回 cmdline 真的包含 pattern 且不是 pgrep/grep/sudo 自身的 PID 列表"""
    si, so, se = cli.exec_command(
        f"{SUDO} ps -eo pid=,cmd= | grep {pattern} | grep -v grep | grep -v 'sudo -n ps' | grep -v 'pgrep' | awk '{{print $1}}'",
        timeout=30,
    )
    out = so.read().decode(errors="replace")
    pids = []
    for line in out.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def driver_alive(cli) -> bool:
    return bool(_real_pids(cli, "adaptive_run.py"))


def retry_driver_alive(cli) -> bool:
    return bool(_real_pids(cli, "glm_retry_driver.py"))


def wait_main_driver_done(cli) -> None:
    log("等主 driver 跑完 (S-KIMI-WATER_AGENT 收尾)...")
    t0 = time.time()
    last_note = 0
    confirmed_dead_cnt = 0
    while True:
        alive = driver_alive(cli)
        if not alive:
            confirmed_dead_cnt += 1
            if confirmed_dead_cnt >= 2:
                log(f"主 driver 已连续 {confirmed_dead_cnt} 次确认退出")
                return
        else:
            confirmed_dead_cnt = 0
        if time.time() - t0 > TIMEOUT_S:
            raise TimeoutError(f"主 driver 跑了 {TIMEOUT_S}s 还没死, 退出等")
        if time.time() - last_note > 600:
            try:
                state = json.loads(sudo_read(cli, REMOTE_STATE))
                summary = []
                for sid, v in state["plans"].items():
                    mark = "STUCK" if v.get("stuck") else f"t{len(v.get('completed_tiers', []))}"
                    summary.append(f"{sid}={mark}")
                log("  " + " ".join(summary))
            except Exception:
                pass
            last_note = time.time()
        time.sleep(POLL_S)


def extract_glm_agent_failed_tiers(cli) -> list[int]:
    """从 state.json 取 S-GLM-WATER_AGENT-LIMIT 错误档 (error_rate>5%)"""
    state = json.loads(sudo_read(cli, REMOTE_STATE))
    plan = state["plans"].get("S-GLM-WATER_AGENT-LIMIT", {})
    failed = []
    for h in plan.get("history", []):
        err = h.get("error_rate", 0.0)
        if err > 5.0:
            failed.append(int(h["conc"]))
    return sorted(set(failed))


# ---------- 独立 retry driver ----------

RETRY_DRIVER_SCRIPT = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GLM 复测 driver — 独立单 sid 串行, 不依赖 adaptive_run.MODEL_ORDER
扫 plans/GLM_RETRY/*.json, 按字典序串行, 每 sid 跑其 seed_tiers 内所有档
每档通过 subprocess 起 tier_runner.py <plan> <conc>  TIER_KEY_IDX=0 (adaptive_run 决定共用 key 池, 由 tier_runner 内部均摊)
"""
import json, os, subprocess, sys, time
from pathlib import Path

R_PLANS = Path("/root/perftest/all_v2/plans/GLM_RETRY")
R_RESULTS = Path("/root/perftest/all_v2/results_limit_break")
LOG = R_RESULTS / "_glm_retry.log"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER_RUNNER = "/root/perftest/all_v2/bin/tier_runner.py"


def log(msg):
    line = f"[{time.strftime('%F %T')}] [GLM-RETRY] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def run_one(plan_path: Path, conc: int, n_keys: int) -> int:
    """单档: 若 n_keys>1, 起 n_keys 子进程并发 (每个 TIER_KEY_IDX=i 一个),
    等所有子进程结束后, adaptive_run.py 风格的合并靠 watcher/pull 后端做
    """
    sid = plan_path.stem
    log(f"{sid} c{conc} begin (keys={n_keys})")
    procs = []
    for kidx in range(n_keys):
        env = os.environ.copy()
        env["TIER_KEY_IDX"] = str(kidx)
        cmd = [PY, TIER_RUNNER, str(plan_path), str(conc)]
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
    rcs = [p.wait() for p in procs]
    log(f"{sid} c{conc} done rcs={rcs}")
    return max(rcs) if rcs else 0


def main():
    plan_files = sorted(R_PLANS.glob("*.json"))
    if not plan_files:
        log("GLM_RETRY 目录无 plan, 退出")
        return 1
    log(f"扫到 {len(plan_files)} 个 plan: {[p.name for p in plan_files]}")
    for pf in plan_files:
        plan = json.loads(pf.read_text(encoding="utf-8"))
        sid = plan["sid"]
        tiers = plan.get("seed_tiers") or plan.get("tiers") or []
        n_keys = int(plan.get("n_keys_to_run", 1))
        log(f"== {sid}  tiers={tiers}  n_keys={n_keys}")
        for conc in tiers:
            rc = run_one(pf, conc, n_keys)
            if rc != 0:
                log(f"  c{conc} rc={rc}, 继续下一档")
        log(f"== {sid}  全部跑完")
    log("GLM-RETRY 全部跑完")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def push_retry_assets(cli, plans: list[Path]) -> None:
    # 1. 建远端目录
    si, so, se = cli.exec_command(f"{SUDO} mkdir -p {REMOTE_RETRY_PLAN_DIR}", timeout=30)
    # 2. 推 plan
    for p in plans:
        rp = f"{REMOTE_RETRY_PLAN_DIR}/{p.name}"
        log(f"推送 {p.name} → {rp}")
        sudo_write(cli, rp, p.read_text(encoding="utf-8"))
    # 3. 推 retry driver
    retry_driver_rp = f"{REMOTE_BIN}/glm_retry_driver.py"
    log(f"推送 glm_retry_driver.py → {retry_driver_rp}")
    sudo_write(cli, retry_driver_rp, RETRY_DRIVER_SCRIPT)


def launch_retry_driver(cli) -> int:
    """拆两步起:
    step 1 — 用 setsid + & 直接投放, 应用 -m 5 timeout 不阻塞 so.read()
             关键: nohup + redirect 内嵌, 不要让 bash 等 echo $!
    step 2 — 睡 1s, 用 pgrep 拿真实 PID
    """
    # 用 setsid -f (fork 模式) 立刻返回, nohup 内部由 setsid 自己处理
    cmd = (
        f"{SUDO} env PYTHONPATH=/root/perftest/evalscope-deps "
        f"setsid -f /root/perftest/server_bundle_scenarios/.venv/bin/python "
        f"{REMOTE_BIN}/glm_retry_driver.py "
        f">> {REMOTE_RETRY_LOG} 2>&1 < /dev/null"
    )
    si, so, se = cli.exec_command(cmd, timeout=10)
    # 这种 setsid -f 启动方式, channel 会立刻关闭, 不阻塞
    try:
        _ = so.read()
    except Exception:
        pass
    time.sleep(1.5)
    pids = _real_pids(cli, "glm_retry_driver.py")
    if not pids:
        raise RuntimeError("GLM retry driver 起不来, 查 _glm_retry.log")
    pid = pids[0]
    log(f"GLM retry driver 起, PID={pid}")
    return pid


def main() -> int:
    wait = "--wait" in sys.argv
    now = "--now" in sys.argv
    plan_only = "--plan-only" in sys.argv

    cli = ssh_client()

    if not now and not plan_only:
        wait_main_driver_done(cli)

    if retry_driver_alive(cli):
        log("GLM retry driver 已经在跑, 不重复起")
        return 0

    # 抽 AGENT 错误档
    try:
        agent_failed = extract_glm_agent_failed_tiers(cli)
        log(f"AGENT 错误档(error_rate>5%): {agent_failed}")
    except Exception as e:
        log(f"抽 AGENT 错误档失败 ({e}), 跳过 AGENT 复测")
        agent_failed = []

    # 本地生 plan
    log("生成 retry plan ...")
    cmd = [sys.executable, str(HERE / "make_glm_retry_plans.py")]
    if agent_failed:
        cmd += ["--agent-tiers", ",".join(f"c{t}" for t in agent_failed)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(HERE))
    print(r.stdout)
    if r.returncode != 0:
        log(f"make_glm_retry_plans 失败: {r.stderr}")
        return 1

    plans = list((HERE / "plans_retry").glob("*.json"))
    log(f"本次 retry plan: {[p.name for p in plans]}")
    if plan_only:
        return 0

    if not plans:
        log("没生成任何 retry plan, 退出")
        return 0

    push_retry_assets(cli, plans)

    # 双保险: 起 retry driver 前再次确认主 driver 已退出
    if driver_alive(cli):
        log("!! 主 driver 还活, 取消 retry, 退出 (避免与主 driver 抢 quota)")
        return 2

    pid = launch_retry_driver(cli)

    sudo_write(cli, f"{REMOTE_RESULTS}/_glm_retry_run.json",
               json.dumps({"pid": pid, "ts": time.time(),
                           "sids": [p.stem for p in plans]}, indent=2))
    log(f"GLM retry 已起, watcher 会把产出的 c*.json 拉到本地嵌图")

    # 等 retry driver 死, 跑 errclass 分析 (后台, 不阻塞 exit)
    if wait or now:  # 仅在交互模式跑 — schtasks 那次由后续 watcher 验
        log("等 GLM retry driver 跑完...")
        t0 = time.time()
        while retry_driver_alive(cli):
            if time.time() - t0 > TIMEOUT_S:
                log("GLM retry 超过 8h, 退出等")
                break
            time.sleep(POLL_S)
        log("GLM retry driver 已退出 — 跑 errclass analyzer")
        cmd = [sys.executable, str(HERE / "glm_errclass_analyzer.py")]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", cwd=str(HERE))
        print(r.stdout)
        if r.returncode != 0:
            log(f"errclass analyzer 失败: {r.stderr}")
    cli.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
