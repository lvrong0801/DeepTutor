"""一次性：补 KIMI 7 个 GEN 常规场景的 c10 + c11 两档（共 14 档）"""
import sys, json, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from creds import ssh_client

REMOTE_BASE = "/root/perftest/all_v2"
REMOTE_PLANS = f"{REMOTE_BASE}/plans"
REMOTE_RESULTS = f"{REMOTE_BASE}/results_all_v2_20261107"
REMOTE_TIER_RUNNER = f"{REMOTE_BASE}/bin/tier_runner.py"
PYBIN = "/root/perftest/server_bundle_scenarios/.venv/bin/python"

SCENARIOS = ["1K_1K", "2K_2K", "4K_4K", "8K_1K", "16K_1K", "32K_1K", "64K_1K"]
CONCS = [10, 11]
LOCAL_PLANS_ROOT = Path(__file__).parent / "sweep" / "plans" / "KIMI"

def run_one(scen: str, conc: int, ssh) -> dict:
    sid = f"S-KIMI-GEN_{scen}"
    local_plan_fp = LOCAL_PLANS_ROOT / f"{sid}.json"
    if not local_plan_fp.exists():
        return {"sid": sid, "conc": conc, "status": "SKIP_NO_PLAN"}

    # 已存在跳过
    sftp = ssh.open_sftp()
    remote_target = f"{REMOTE_RESULTS}/{sid}/c{conc}.json"
    try:
        sftp.stat(remote_target)
        sftp.close()
        return {"sid": sid, "conc": conc, "status": "ALREADY_EXISTS"}
    except IOError:
        pass

    plan = json.loads(local_plan_fp.read_text(encoding="utf-8"))
    plan["outputs_dir"] = REMOTE_RESULTS
    plan["tiers"] = [conc]
    remote_plan = f"{REMOTE_PLANS}/KIMI/{sid}__c{conc}.json"

    try:
        sftp.mkdir(f"{REMOTE_PLANS}/KIMI")
    except IOError:
        pass
    with sftp.open(remote_plan, "w") as f:
        f.write(json.dumps(plan, ensure_ascii=False, indent=1))
    sftp.close()

    log = f"/tmp/_c{conc}_{sid}.log"
    cmd = (
        f"cd {REMOTE_BASE} && nohup {PYBIN} {REMOTE_TIER_RUNNER} {remote_plan} {conc} step "
        f"> {log} 2>&1 & echo $!"
    )
    stdin, stdout, stderr = ssh.exec_command(cmd)
    pid = int(stdout.read().decode().strip())
    t0 = time.time()
    while time.time() - t0 < 600:
        stdin, stdout, stderr = ssh.exec_command(f"test -f {remote_target} && echo DONE || (ps -p {pid} > /dev/null && echo RUNNING || echo EXIT_NODATA)")
        st = stdout.read().decode().strip()
        if st == "DONE":
            return {"sid": sid, "conc": conc, "status": "OK", "pid": pid, "elapsed": round(time.time()-t0,1)}
        if st == "EXIT_NODATA":
            stdin, stdout, stderr = ssh.exec_command(f"tail -30 {log}")
            tail = stdout.read().decode()
            return {"sid": sid, "conc": conc, "status": "FAIL", "pid": pid, "log_tail": tail}
        time.sleep(5)
    return {"sid": sid, "conc": conc, "status": "TIMEOUT", "pid": pid}

def main():
    results = []
    with ssh_client() as ssh:
        for scen in SCENARIOS:
            for conc in CONCS:
                r = run_one(scen, conc, ssh)
                print(f"[{r['status']}] {r['sid']} c{r['conc']}  pid={r.get('pid')}  elapsed={r.get('elapsed')}", flush=True)
                if r["status"] == "FAIL":
                    print(f"  log_tail:\n{r.get('log_tail','')}", flush=True)
                results.append(r)
                time.sleep(2)
    ok = sum(1 for r in results if r["status"] in ("OK","ALREADY_EXISTS"))
    fail = sum(1 for r in results if r["status"] not in ("OK","ALREADY_EXISTS"))
    print(f"\n=== DONE: OK={ok} FAIL={fail} ===")

if __name__ == "__main__":
    main()
