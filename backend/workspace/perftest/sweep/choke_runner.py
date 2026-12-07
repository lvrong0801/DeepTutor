# -*- coding: utf-8 -*-
"""CHOKE_OFF 黑场/夹紧场景执行器（用 sweep 档位扫水位以上）

逻辑与 sweep_orchestrator 一致，但水位档是：
  1.2×水位、1.4×水位、1.6×水位（每档定窗 duration）

定位：在网关出现受限前找到 choke-off point。当超过水位的档位 error_rate 超过阈值，
说明这是该并发档位不能避免受限。

产物: outputs_dir/S-<MODEL>-CHOKE/c<water>.json
"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    plan_path = os.path.abspath(sys.argv[1])
    plan = json.load(open(plan_path, encoding="utf-8"))
    water = int(plan["water_conc"])
    choke_ratios = plan.get("choke_ratios") or [1.2, 1.4, 1.6]
    tiers = [max(1, int(water * r)) for r in choke_ratios]

    # 修改一个临时 plan，复用 sweep_orchestrator
    tmp_plan = dict(plan)
    tmp_plan["tiers"] = tiers
    import copy
    tmp_file = os.path.join(HERE, f"_choketmp_{plan['sid']}.json")
    json.dump(tmp_plan, open(tmp_file, "w", encoding="utf-8"))
    try:
        cmd = [sys.executable, os.path.join(HERE, "sweep_orchestrator.py"),
               tmp_file, "--resume", "--retry-bad", "1"]
        p = subprocess.run(cmd)
        sys.exit(p.returncode)
    finally:
        if os.path.exists(tmp_file):
            os.unlink(tmp_file)


if __name__ == "__main__":
    main()
