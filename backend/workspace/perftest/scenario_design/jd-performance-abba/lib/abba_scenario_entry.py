#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单场景×单臂×单轮独立执行入口，捕获逐请求ID响应头。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path


def atomic_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main(scenario_dir: Path):
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-id", required=True, choices=["round-01", "round-02"])
    parser.add_argument("--arm", required=True, choices=["A", "B"])
    parser.add_argument("--attempt-id", default="attempt-0001")
    args = parser.parse_args()
    if not re.fullmatch(r"attempt-[0-9]{4}", args.attempt_id):
        raise SystemExit("attempt-id必须为attempt-NNNN")
    scenario_dir = scenario_dir.resolve()
    root = scenario_dir.parent.parent
    contract = json.loads((root / "abba_contract.json").read_text(encoding="utf-8"))
    arm_config = contract["arms"][args.arm]
    plan = json.loads((scenario_dir / "plan.json").read_text(encoding="utf-8"))
    block = scenario_dir / args.round_id / args.arm
    attempt = block / args.attempt_id
    if attempt.exists():
        raise SystemExit(f"拒绝复用已存在attempt: {attempt}")
    results, logs, tmp = attempt / "results", attempt / "logs", attempt / "tmp"
    for path in (results, logs, tmp):
        path.mkdir(parents=True, exist_ok=False)
    plan.update({
        "url": arm_config["chat_url"], "models_url": arm_config["models_url"],
        "model": arm_config["model"], "api_key": arm_config.get("api_key"),
        "api_keys": [arm_config["api_key"]] if arm_config.get("api_key") else [],
        "arm": args.arm, "round_id": args.round_id, "capture_headers": True,
        "prompt_file": str(scenario_dir / "data" / f"{args.round_id}-{args.arm}-prompts.txt"),
        "outputs_dir": str(results),
    })
    runtime_plan = attempt / "plan.runtime.json"
    atomic_json(runtime_plan, plan)
    identity = {"run_id": plan["run_id"], "scenario_id": plan["sid"], "round_id": args.round_id,
                "arm": args.arm, "attempt_id": args.attempt_id}
    atomic_json(attempt / "executor_identity.json", {**identity, "pid": os.getpid(),
                "cwd": str(scenario_dir), "results": str(results), "model": plan["model"],
                "concurrency": plan["concurrency"], "prompt_file": plan["prompt_file"]})
    os.environ.update({"TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)})
    lib = root / "lib"
    sys.path.insert(0, str(lib))
    if os.environ.get("JD_SYNTHETIC_TEST") != "1":
        import header_capture
        header_capture.install(logs / "response_headers.jsonl", identity)
    sys.argv = [str(lib / "tier_runner.py"), str(runtime_plan), str(plan["concurrency"]), args.attempt_id]
    import tier_runner
    tier_runner.main()


if __name__ == "__main__":
    main(Path.cwd())
