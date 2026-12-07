#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单独跑 water_v2 pull + copy plans, 用于提前生成 DS 桌面报告"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from orchestrate_after_v2 import step1_pull_v2_results, step2_copy_v2_plans

if __name__ == "__main__":
    print("[pull_v2_local] step1: pull v2 results ...")
    step1_pull_v2_results()
    print("[pull_v2_local] step2: copy plans ...")
    step2_copy_v2_plans()
    print("[pull_v2_local] done")
