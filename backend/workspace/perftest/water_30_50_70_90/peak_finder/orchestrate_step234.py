#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跳过 step0 (verify_and_repair 已 kill), 直接 step1-step4:
1. 拉回 results_ds_glm_peak
2. 跑 make_water_v2_plans.py 生成 6 个 v2 plan
3. 推 6 个 plan 上远端
4. 触发远端 start_water_v2.sh
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from orchestrate_after_peak import (
    step1_pull_peak_results,
    step2_make_v2_plans,
    step3_push_v2_plans,
    step4_start_water_v2,
)

if __name__ == "__main__":
    print(f"[orchestrate_step234] cwd={os.getcwd()} (跳过 step0 verify_and_repair)")
    step1_pull_peak_results()
    step2_make_v2_plans()
    step3_push_v2_plans()
    step4_start_water_v2()
    print("[orchestrate_step234] 全部完成 → WATER_V2 队列已起")
