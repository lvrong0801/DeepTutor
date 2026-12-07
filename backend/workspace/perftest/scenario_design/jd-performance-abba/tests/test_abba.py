#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class AbbaTests(unittest.TestCase):
    def make_root(self, parent):
        root = Path(parent) / "JD-SYNTH-ABBA"
        (root / "lib").mkdir(parents=True)
        for name in ("jd_baseline.py", "abba_scenario_entry.py", "abba_analyze.py", "abba_report.py", "header_capture.py"):
            shutil.copyfile(ROOT / "lib" / name, root / "lib" / name)
        shutil.copyfile(ROOT / "tests" / "synthetic_tier_runner.py", root / "lib" / "tier_runner.py")
        shutil.copyfile(ROOT / "abba_queue.py", root / "abba_queue.py")
        shutil.copyfile(ROOT / "official_baseline.json", root / "official_baseline.json")
        baseline = json.loads((ROOT / "official_baseline.json").read_text(encoding="utf-8"))
        scenes = []
        for source in baseline["scenarios"][:2]:
            sid = source["scenario_id"]; directory = root / "scenarios" / sid
            (directory / "data").mkdir(parents=True)
            source["planned_requests"] = 2
            plan = {"run_id": "JD-SYNTH-ABBA", "sid": sid, "requests": 2,
                    "concurrency": source["concurrency"], "io_in_tok_target": source["input_tokens"],
                    "io_out_tok": source["output_tokens"], "baseline": source,
                    "instance_map_file": str(root / "instance_map.jsonl")}
            (directory / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            (directory / "run.py").write_text("import sys\nfrom pathlib import Path\n"
                "HERE=Path(__file__).resolve().parent\nsys.path.insert(0,str(HERE.parent.parent/'lib'))\n"
                "from abba_scenario_entry import main\nmain(HERE)\n", encoding="utf-8")
            for arm in ("A", "B"):
                (directory / "data" / f"round-01-{arm}-prompts.txt").write_text(
                    f"fixture-{sid}-{arm}-0\nfixture-{sid}-{arm}-1\n", encoding="utf-8")
            scenes.append({"scenario_id": sid, "input_tokens": source["input_tokens"],
                           "output_tokens": source["output_tokens"], "concurrency": source["concurrency"],
                           "requests": 2, "plan": f"scenarios/{sid}/plan.json"})
        contract = {"run_id": "JD-SYNTH-ABBA", "arms": {
            "A": {"name": "synthetic-gateway", "chat_url": "http://synthetic-a.invalid", "models_url": "http://synthetic-a.invalid", "model": "synthetic", "api_key": None},
            "B": {"name": "synthetic-direct", "chat_url": "http://synthetic-b.invalid", "models_url": "http://synthetic-b.invalid", "model": "synthetic", "api_key": None}},
            "schedule": {"round-01": ["A", "B"]}, "execution": {"mode": "synthetic", "cooldown_s": 0, "max_block_seconds": 30},
            "scenarios": scenes, "instance_map_file": str(root / "instance_map.jsonl")}
        (root / "abba_contract.json").write_text(json.dumps(contract), encoding="utf-8")
        datasets = []
        for scene in scenes:
            for arm in ("A", "B"):
                prompt = root / "scenarios" / scene["scenario_id"] / "data" / f"round-01-{arm}-prompts.txt"
                datasets.append({"scenario_id": scene["scenario_id"], "arm": arm, "round_id": "round-01", "sha256": sha(prompt)})
        (root / "prepared.ok").write_text(json.dumps({"datasets": datasets, "contract_sha256": sha(root / "abba_contract.json")}), encoding="utf-8")
        mappings = [{"upstream_request_id": f"req-synth-{arm}-instance", "upstream_instance_id": "instance-01", "weight_version": "default"} for arm in ("A", "B")]
        (root / "instance_map.jsonl").write_text("\n".join(json.dumps(x) for x in mappings) + "\n", encoding="utf-8")
        return root

    def test_dual_arm_id_alignment_and_isolated_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_root(temp)
            env = dict(os.environ, JD_SYNTHETIC_TEST="1")
            command = [sys.executable, str(root / "abba_queue.py"), "--root", str(root)]
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
            debug_files = list(root.glob("scenarios/*/logs/*")) + list(root.glob("logs/*"))
            debug = "\n".join(str(p) + "\n" + p.read_text(encoding="utf-8", errors="replace")[-3000:] for p in debug_files)
            self.assertEqual(0, result.returncode, result.stdout + "\n" + result.stderr + "\n" + debug)
            state = json.loads((root / "run_state.json").read_text(encoding="utf-8"))
            self.assertEqual("completed", state["status"])
            self.assertEqual(4, len(state["completed"]))
            dbs = list(root.glob("scenarios/*/round-01/*/attempt-*/results/**/benchmark_data.db"))
            self.assertEqual(4, len(dbs))
            summary = json.loads((root / "abba_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(8, summary["coverage"]["headers_mapped"])
            self.assertEqual(8, summary["coverage"]["instance_mapped"])
            self.assertEqual(4, summary["coverage"]["same_instance_pairs"])
            self.assertTrue(summary["same_instance_conclusion_available"])
            resume = subprocess.run(command + ["--resume"], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(0, resume.returncode, resume.stdout + resume.stderr)
            self.assertEqual(4, len(list(root.glob("scenarios/*/round-01/*/attempt-*"))))


if __name__ == "__main__":
    unittest.main(verbosity=2)
