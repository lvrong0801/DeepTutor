# -*- coding: utf-8 -*-
"""水位 70/90 档队列看守: 等队列 DONE -> 回填 PFR -> 刷新本地报告."""
import os
import subprocess
import time

LOG = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend\workspace\perftest\night_orchestrator.log"
MANIFEST = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend\workspace\perftest\PR-1\run_manifest_20261103_water7090.txt"
PY = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\.venv\Scripts\python.exe"
DIR = os.path.dirname(os.path.abspath(__file__))
SCENES = ["PS-036", "PS-037", "PS-038", "PS-039", "PS-040", "PS-041"]


def log(msg):
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    log("=== 水位7090 看守启动 ===")
    deadline = time.time() + 4 * 3600
    while time.time() < deadline:
        try:
            if "WATER7090 QUEUE DONE" in open(MANIFEST, encoding="utf-8", errors="replace").read():
                break
        except FileNotFoundError:
            pass
        time.sleep(120)
    else:
        log("!! 水位7090 队列超时未完")
        return

    log("队列完成,开始回填 PS-036~041")
    for extra in (["--dry-run"], []):
        p = subprocess.run([PY, os.path.join(DIR, "backfill_runs.py"), "--scenes", *SCENES,
                            "--manifest", MANIFEST, *extra],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        log(f"backfill {'dry' if extra else 'insert'} exit={p.returncode}\n{(p.stdout or '')[-1500:]}\n{(p.stderr or '')[-500:]}")
    log("刷新本地报告")
    p = subprocess.run([PY, os.path.join(DIR, "generate_model_reports.py"), "--env", "local"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(f"reports exit={p.returncode} {(p.stdout or '')[-300:]}")
    log("=== 水位7090 看守完成 ===")


if __name__ == "__main__":
    main()
