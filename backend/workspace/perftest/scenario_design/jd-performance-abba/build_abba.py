#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成20场景×2臂×2轮ABBA自治场景，合计4000正式请求。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERF_ROOT = HERE.parent.parent
sys.path.insert(0, str(PERF_ROOT))
from creds import PROD_KEY  # noqa: E402

RUN_ID = "JD-KIMI-PRO-ABBA-V1"
REMOTE_ROOT = "/root/perftest/jd_performance_abba/" + RUN_ID


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_json(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main():
    baseline_source = HERE.parent / "jd-performance-baseline" / "official_baseline.json"
    baseline = json.loads(baseline_source.read_text(encoding="utf-8"))
    shutil.copyfile(baseline_source, HERE / "official_baseline.json")
    for name in ("abba_scenario_entry.py", "abba_analyze.py", "abba_report.py"):
        source = HERE / name
        if not source.exists():
            raise SystemExit(f"缺少{source}")
        shutil.copyfile(source, HERE / "lib" / name)
    contracts = {
        "schema_version": 1, "display_name": "京东-性能测试-ABBA验证", "run_id": RUN_ID,
        "remote_root": REMOTE_ROOT,
        "arms": {
            "A": {"name": "生产网关", "base_url": "https://www.jsbjtoken.com",
                  "chat_url": "https://www.jsbjtoken.com/v1/chat/completions",
                  "models_url": "https://www.jsbjtoken.com/v1/models",
                  "model": "Kimi-K3.1-Pro", "api_key": PROD_KEY},
            "B": {"name": "机房直连", "base_url": "http://10.130.10.101:8000",
                  "chat_url": "http://10.130.10.101:8000/v1/chat/completions",
                  "models_url": "http://10.130.10.101:8000/v1/models",
                  "model": "kimi-k3.1-pro", "api_key": None},
        },
        "schedule": {"round-01": ["A", "B"], "round-02": ["B", "A"]},
        "execution": {"cooldown_s": 30, "max_block_seconds": 8100,
                      "runner": "evalscope", "capture_headers": True},
        "isolation": {"namespace": "run+scenario+round+arm+attempt", "datasets": 80,
                      "cross_scenario_cache_busting": True, "shared_lib_read_only": True},
        "instance_map_file": REMOTE_ROOT + "/instance_map.jsonl",
        "total_planned_requests": 4000,
        "scenarios": [],
    }
    for scene in baseline["scenarios"]:
        sid = scene["scenario_id"]
        directory = HERE / "scenarios" / sid
        (directory / "data").mkdir(parents=True, exist_ok=True)
        plan = {"run_id": RUN_ID, "sid": sid, "scenario": "JD_ABBA_BASELINE",
                "duration": 7200, "read_timeout": 1800, "max_tokens": scene["output_tokens"],
                "io_profile": f"I{scene['input_tokens']}_O{scene['output_tokens']}",
                "io_in_tok": scene["input_tokens"], "io_in_tok_target": scene["input_tokens"],
                "io_out_tok": scene["output_tokens"], "requests": scene["planned_requests"],
                "concurrency": scene["concurrency"], "min_success_ratio": 0.0,
                "baseline": scene, "instance_map_file": contracts["instance_map_file"]}
        atomic_json(directory / "plan.json", plan)
        entry = '''import sys
from pathlib import Path
SCENARIO_DIR=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENARIO_DIR.parent.parent/"lib"))
from abba_scenario_entry import main
main(SCENARIO_DIR)
'''
        (directory / "run.py").write_text(entry, encoding="utf-8", newline="\n")
        (directory / "run.sh").write_text(
            '#!/usr/bin/env bash\nset -euo pipefail\nHERE="$(cd "$(dirname "$0")" && pwd)"\n'
            'exec "${JD_PYTHON:-/root/perftest/venv-evalscope/bin/python}" "$HERE/run.py" "$@"\n',
            encoding="utf-8", newline="\n")
        contracts["scenarios"].append({"scenario_id": sid, "input_tokens": scene["input_tokens"],
            "output_tokens": scene["output_tokens"], "concurrency": scene["concurrency"],
            "requests": scene["planned_requests"], "plan": f"scenarios/{sid}/plan.json"})
    atomic_json(HERE / "abba_contract.json", contracts)
    manifest = {"run_id": RUN_ID, "files": {}}
    for path in sorted(HERE.rglob("*")):
        if not path.is_file() or path.name == "asset_manifest.json" or "results" in path.parts:
            continue
        if "round-01" in path.parts or "round-02" in path.parts or "_deploy" in path.parts:
            continue
        if path.suffix in (".py", ".json", ".sh"):
            manifest["files"][path.relative_to(HERE).as_posix()] = {"sha256": sha(path), "bytes": path.stat().st_size}
    atomic_json(HERE / "asset_manifest.json", manifest)
    print(json.dumps({"run_id": RUN_ID, "scenarios": 20, "blocks": 80,
                      "requests": contracts["total_planned_requests"], "remote_root": REMOTE_ROOT}))


if __name__ == "__main__":
    main()
