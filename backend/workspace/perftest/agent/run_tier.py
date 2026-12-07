# -*- coding: utf-8 -*-
"""单档调度包装: 解析 plan + 并发参数, 调用 agent_runner, 并把输出汇总到 results/<sid>/summary.json
用法: python run_tier.py <plan.json> <conc>
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def main():
    plan_path, conc = sys.argv[1], int(sys.argv[2])
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    out_root = plan.get("outputs_dir") or os.path.join(os.path.dirname(os.path.abspath(plan_path)), "results")
    out_dir = os.path.join(out_root, sid)
    os.makedirs(out_dir, exist_ok=True)
    out_file = os.path.join(out_dir, f"agent_c{conc}.json")

    # 已有完整结果则跳过(断点续跑)
    if os.path.exists(out_file):
        d = json.load(open(out_file, encoding="utf-8"))
        if d.get("status") == "completed":
            print("已有结果, 跳过:", out_file)
            return

    py = os.environ.get("PY") or sys.executable
    cmd = [py, os.path.join(os.path.dirname(_here()), "agent_runner.py"), plan_path, str(conc)]
    print("启动:", " ".join(cmd))
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=False)
    print(f"退出 code={r.returncode}, 耗时 {time.time()-t0:.0f}s")
    sys.exit(r.returncode)


def _here():
    return os.path.dirname(os.path.abspath(__file__))


if __name__ == "__main__":
    main()
