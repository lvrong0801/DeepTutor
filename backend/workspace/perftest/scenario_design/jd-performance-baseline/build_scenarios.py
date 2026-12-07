#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创建“京东-性能测试”20个物理隔离场景及唯一运行合同。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

from jd_baseline import INPUTS, OUTPUTS, scenario_id

HERE = Path(__file__).resolve().parent
PERFTEST_ROOT = HERE.parent.parent
DEFAULT_RUN_ID = "JD-KIMI-PRO-BASELINE-V2"
TARGET_BASE = "http://10.130.10.101:8000"
TARGET_CHAT = TARGET_BASE + "/v1/chat/completions"
TARGET_MODELS = TARGET_BASE + "/v1/models"
MODEL = "kimi-k3.1-pro"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default=DEFAULT_RUN_ID)
    ap.add_argument("--remote-root", default="/root/perftest/jd_performance_baseline/" + DEFAULT_RUN_ID)
    args = ap.parse_args()
    baseline = json.loads((HERE / "official_baseline.json").read_text(encoding="utf-8"))
    remote_root = args.remote_root.rstrip("/")
    contract_path = HERE / "run_contract.json"
    if contract_path.exists():
        previous = json.loads(contract_path.read_text(encoding="utf-8"))
        if previous["run_id"] != args.run_id or previous["remote_root"] != remote_root:
            raise SystemExit("已有不同run合同；请复制到新场景根，禁止在同目录混放运行批次")

    lib = HERE / "lib"
    lib.mkdir(exist_ok=True)
    sources = {
        "tier_runner.py": PERFTEST_ROOT / "sweep" / "tier_runner.py",
        "prompt_synth.py": PERFTEST_ROOT / "sweep" / "prompt_synth.py",
        "prod_metrics_19.py": PERFTEST_ROOT / "sweep" / "prod_metrics_19.py",
        "jd_baseline.py": HERE / "jd_baseline.py",
        "scenario_entry.py": HERE / "scenario_entry.py",
        "analyze.py": HERE / "analyze.py",
        "report.py": HERE / "report.py",
    }
    for name, source in sources.items():
        if not source.exists():
            raise SystemExit(f"缺少共享库源文件: {source}")
        shutil.copyfile(source, lib / name)

    plans = []
    for scene in baseline["scenarios"]:
        i, o = scene["input_tokens"], scene["output_tokens"]
        sid = scenario_id(i, o)
        scenario_dir = HERE / "scenarios" / sid
        for child in ("data", "attempts", "logs", "tmp"):
            (scenario_dir / child).mkdir(parents=True, exist_ok=True)
        remote_scenario = f"{remote_root}/scenarios/{sid}"
        plan = {
            "schema_version": 1,
            "run_id": args.run_id,
            "sid": sid,
            "scenario": "JD_PERFORMANCE_ADMISSION_BASELINE",
            "title": f"京东-性能测试 input={i} output={o} concurrent={scene['concurrency']}",
            "runner": "evalscope",
            "url": TARGET_CHAT,
            "models_url": TARGET_MODELS,
            "api_key": None,
            "api_keys": [],
            "model": MODEL,
            "model_key": "KIMI_PRO",
            "target_granularity": "direct_datacenter_inference_endpoint",
            "duration": 7200,
            "read_timeout": 1800,
            "cooldown": 30,
            "max_tokens": o,
            "io_profile": f"I{i}_O{o}",
            "io_in_tok": i,
            "io_out_tok": o,
            "io_in_tok_target": i,
            "requests": scene["planned_requests"],
            "min_success_ratio": 0.0,
            "concurrency": scene["concurrency"],
            "tiers": [scene["concurrency"]],
            "prompt_file": f"{remote_scenario}/data/prompts.txt",
            "prompt_lines": scene["planned_requests"],
            "outputs_dir": f"{remote_scenario}/attempts/direct/results",
            "baseline": scene,
            "report_scope": baseline["scope"],
            "source_report_sha256": baseline["report_sha256"],
        }
        atomic_json(scenario_dir / "plan.json", plan)
        entry = f'''#!/usr/bin/env python3
# 独立场景入口；共享库只读，所有写入限定在本场景attempt目录。
import os
import sys
from pathlib import Path
SCENARIO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENARIO_DIR.parent.parent / "lib"))
from scenario_entry import main
if __name__ == "__main__":
    os.chdir(SCENARIO_DIR)
    main(SCENARIO_DIR)
'''
        (scenario_dir / "run.py").write_text(entry, encoding="utf-8", newline="\n")
        (scenario_dir / "run.sh").write_text(
            '#!/usr/bin/env bash\nset -euo pipefail\nHERE="$(cd "$(dirname "$0")" && pwd)"\n'
            'exec "${JD_PYTHON:-/root/perftest/venv-evalscope/bin/python}" "$HERE/run.py" "$@"\n',
            encoding="utf-8", newline="\n")
        (scenario_dir / "run.sh").chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR |
                                       stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        plans.append({"scenario_id": sid, "input_tokens": i, "output_tokens": o,
                      "concurrency": scene["concurrency"], "requests": scene["planned_requests"],
                      "plan": f"scenarios/{sid}/plan.json", "entry": f"scenarios/{sid}/run.py"})

    files = [lib / name for name in sorted(sources)] + [HERE / "official_baseline.json"]
    contract = {
        "schema_version": 1,
        "display_name": "京东-性能测试",
        "scope": baseline["scope"],
        "run_id": args.run_id,
        "remote_root": remote_root,
        "python": "/root/perftest/venv-evalscope/bin/python",
        "target": {"base_url": TARGET_BASE, "chat_url": TARGET_CHAT,
                   "models_url": TARGET_MODELS, "model": MODEL, "api_key_required": False},
        "source_report": {"path": baseline["report_name"], "sha256": baseline["report_sha256"],
                          "official_job_id": baseline["official_job_id"]},
        "execution": {"mode": "production", "scenario_order": [p["scenario_id"] for p in plans],
                      "executor": "lib/tier_runner.py", "cooldown_s": 30,
                      "max_scenario_seconds": 8100, "retry_failed": False},
        "isolation": {"namespace": "scenario_id+run_id+attempt_id",
                      "shared_lib_read_only": True, "scenario_data_per_copy": True,
                      "unique_sqlite_per_attempt": True, "cross_scenario_cleanup": False},
        "scenarios": plans,
        "shared_sha256": {f"lib/{p.name}": sha256(p) for p in files if p.parent == lib},
        "official_baseline_sha256": sha256(HERE / "official_baseline.json"),
        "total_planned_requests": sum(p["requests"] for p in plans),
    }
    atomic_json(contract_path, contract)
    manifest = {"run_id": args.run_id, "files": {}}
    for path in sorted(HERE.rglob("*")):
        if (not path.is_file() or "attempts" in path.parts or "results" in path.parts
                or "_deploy" in path.parts or path.name == "asset_manifest.json"):
            continue
        if path.suffix in (".py", ".sh", ".json"):
            manifest["files"][path.relative_to(HERE).as_posix()] = {
                "sha256": sha256(path), "bytes": path.stat().st_size}
    atomic_json(HERE / "asset_manifest.json", manifest)
    print(json.dumps({"display_name": contract["display_name"], "scenarios": len(plans),
                      "planned_requests": contract["total_planned_requests"], "run_id": args.run_id,
                      "remote_root": remote_root}, ensure_ascii=False))


if __name__ == "__main__":
    main()
