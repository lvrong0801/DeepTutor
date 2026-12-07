#!/usr/bin/env python3
"""Rehearse both forms with zero-network evidence, never model requests."""
import argparse
import csv
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from capacity_kit.contracts import SLO_PROFILES, atomic_json
from capacity_kit.queue import run_queue
from fixtures import complete_evidence_window


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, default=ROOT / "examples")
    args = parser.parse_args()
    if args.base.exists():
        raise FileExistsError(f"Refusing to reuse a rehearsal root; choose a new empty directory: {args.base}")
    args.base.mkdir(parents=True, exist_ok=False)
    manifest_path = args.base / "manifest.json"
    if manifest_path.exists():
        raise FileExistsError(f"Refusing to replace a completed manifest: {manifest_path}")
    template = json.loads((ROOT / "configs" / "model-capacity.example.json").read_text(encoding="utf-8"))
    manifest_rows = []
    for form in ("agent", "dataset"):
        cfg = copy.deepcopy(template)
        cfg.update(scenario_id=f"OFFLINE_{form.upper()}_FRAMEWORK_REHEARSAL", run_id="c128-c544-final-v1")
        if form == "dataset":
            cfg["form"] = "dataset"
            cfg["slo"] = SLO_PROFILES["dataset"]
            cfg["workload"] = {"input_tokens": 8192, "output_tokens": 1024, "turns": 1,
                               "tool_execution": "none", "cache_state": "warm_candidate"}
        output = args.base / cfg["scenario_id"] / cfg["run_id"]
        if output.exists():
            raise FileExistsError(f"Refusing to overwrite an existing rehearsal: {output}")
        target = output / "config.json"
        atomic_json(target, cfg, new=True)
        plan_path = output / "plan.json"
        from capacity_kit.contracts import build_plan
        plan = build_plan(cfg, output)
        atomic_json(plan_path, plan, new=True)
        result = run_queue(plan_path, _test_runner=complete_evidence_window)
        json_report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        assert result["phase"] == "completed_boundary"
        assert len(json_report["observations"]) == 14
        assert json_report["evidence_mode"] == "OFFLINE_SIMULATION_NOT_MEASURED"
        with (output / "panel_19.csv").open(encoding="utf-8-sig", newline="") as handle:
            panel = list(csv.DictReader(handle))
        for record, observation in zip(panel, json_report["observations"]):
            for key, value in observation["metrics"].items():
                if key in record:
                    if value is None:
                        assert record[key] == ""
                    else:
                        assert float(record[key]) == float(value)
        manifest_rows.append({"form": form, "root": str(output), "phase": result["phase"],
                              "observations": result["observations"], "report": str(output / "report.html"),
                              "notice": "OFFLINE_SIMULATION_NOT_MEASURED", "model_requests": 0})
    manifest = {"schema": "capacity-framework-offline-rehearsal/v1", "model_requests": 0,
                "notice": "OFFLINE_SIMULATION_NOT_MEASURED", "runs": manifest_rows}
    # A completed demo is an immutable deliverable, including this manifest.
    atomic_json(manifest_path, manifest, new=True)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()