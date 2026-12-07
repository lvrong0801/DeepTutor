#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单场景独立执行入口：每次attempt使用全新结果、数据库、临时目录。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path


def atomic_json(path: Path, data) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main(scenario_dir: Path):
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt-id", default="attempt-0001")
    args = parser.parse_args()
    if not re.fullmatch(r"attempt-[0-9]{4}", args.attempt_id):
        raise SystemExit("attempt-id必须为attempt-NNNN")
    scenario_dir = scenario_dir.resolve()
    attempt = scenario_dir / "attempts" / args.attempt_id
    if attempt.exists():
        raise SystemExit(f"拒绝复用已存在attempt: {attempt}")
    results = attempt / "results"
    logs = attempt / "logs"
    tmp = attempt / "tmp"
    for path in (results, logs, tmp):
        path.mkdir(parents=True, exist_ok=False)
    plan = json.loads((scenario_dir / "plan.json").read_text(encoding="utf-8"))
    plan["outputs_dir"] = str(results)
    runtime_plan = attempt / "plan.runtime.json"
    atomic_json(runtime_plan, plan)
    atomic_json(attempt / "executor_identity.json", {
        "run_id": plan["run_id"], "scenario_id": plan["sid"], "attempt_id": args.attempt_id,
        "pid": os.getpid(), "cwd": str(scenario_dir), "results": str(results), "tmp": str(tmp),
        "prompt_file": plan["prompt_file"], "model": plan["model"], "concurrency": plan["concurrency"],
    })
    os.environ["TMPDIR"] = str(tmp)
    os.environ["TEMP"] = str(tmp)
    os.environ["TMP"] = str(tmp)
    lib = scenario_dir.parent.parent / "lib"
    sys.path.insert(0, str(lib))
    sys.argv = [str(lib / "tier_runner.py"), str(runtime_plan), str(plan["concurrency"]), args.attempt_id]
    import tier_runner
    tier_runner.main()


if __name__ == "__main__":
    main(Path.cwd())
