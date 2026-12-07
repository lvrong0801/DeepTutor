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
sys.path.insert(0, str(ROOT))
from jd_baseline import compare_scene, percentile


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class BaselineTests(unittest.TestCase):
    def test_official_baseline_is_complete(self):
        data = json.loads((ROOT / "official_baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(20, len(data["scenarios"]))
        self.assertEqual("JOB_20261024043303_7FA", data["official_job_id"])
        first = data["scenarios"][0]
        self.assertEqual((2048, 128, 50, 100),
                         (first["input_tokens"], first["output_tokens"],
                          first["concurrency"], first["planned_requests"]))
        self.assertAlmostEqual(1.69, first["official"]["ttft_ms"]["p50"] / 1000)
        self.assertFalse(data["definitions"]["d_otps"].startswith("实测OTPS÷"))

    def test_metric_formula_and_percentile(self):
        data = json.loads((ROOT / "official_baseline.json").read_text(encoding="utf-8"))
        scene = data["scenarios"][0]
        compared = compare_scene(scene, {"p50": 3.38 * 1000, "p90": 3.92 * 1000},
                                 {"p50": 50.8, "p90": 57.2})
        self.assertAlmostEqual(2.0, compared["ttft"]["p50"]["d"])
        self.assertAlmostEqual(2.0, compared["tpot"]["p90"]["d"])
        self.assertEqual("fail", compared["ttft"]["p50"]["grade"])
        self.assertEqual(15.0, percentile([10, 20], 0.5))

    def test_scenario_reseed_prevents_exact_prefix_reuse(self):
        import prepare_prompts
        body = "".join(f"第{i}句性能测试材料包含不同论据与数据。" for i in range(20))
        prompt = prepare_prompts.prompt_synth.HEAD + body + prepare_prompts.prompt_synth.TAIL
        first = prepare_prompts.reseed_prompt(prompt, 111)
        second = prepare_prompts.reseed_prompt(prompt, 222)
        self.assertNotEqual(first, second)
        self.assertEqual(sorted(first), sorted(second))
        self.assertTrue(first.startswith(prepare_prompts.prompt_synth.HEAD))
        self.assertTrue(first.endswith(prepare_prompts.prompt_synth.TAIL))

    def test_196k_prompt_is_not_filtered_by_evalscope_default(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("jd_tier_runner", ROOT / "lib" / "tier_runner.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cap = module.prompt_length_cap({"io_in_tok_target": 196608})
        self.assertGreaterEqual(cap, 196425)
        self.assertEqual(131072, module.prompt_length_cap({"io_in_tok_target": 65536}))
        with tempfile.TemporaryDirectory() as temp:
            prompt = Path(temp) / "long.txt"
            prompt.write_text("x" * 500000 + "\n", encoding="utf-8")
            self.assertEqual(500001, module.prompt_length_cap({"io_in_tok_target": 196608,
                                                               "prompt_file": str(prompt)}))


class IsolationQueueTests(unittest.TestCase):
    def make_root(self, parent, run_id):
        root = Path(parent) / run_id
        (root / "lib").mkdir(parents=True)
        for name in ("jd_baseline.py", "scenario_entry.py", "analyze.py", "report.py"):
            shutil.copyfile(ROOT / name, root / "lib" / name)
        shutil.copyfile(ROOT.parent.parent / "sweep" / "prod_metrics_19.py", root / "lib" / "prod_metrics_19.py")
        shutil.copyfile(ROOT / "tests" / "synthetic_tier_runner.py", root / "lib" / "tier_runner.py")
        shutil.copyfile(ROOT / "run_queue.py", root / "run_queue.py")
        shutil.copyfile(ROOT / "official_baseline.json", root / "official_baseline.json")
        baseline = json.loads((ROOT / "official_baseline.json").read_text(encoding="utf-8"))
        scenes = []
        for source in baseline["scenarios"][:2]:
            sid = source["scenario_id"]
            source = json.loads(json.dumps(source))
            source["planned_requests"] = 2
            directory = root / "scenarios" / sid
            (directory / "data").mkdir(parents=True)
            (directory / "data" / "prompts.txt").write_text("fixture-a\nfixture-b\n", encoding="utf-8")
            plan = {"run_id": run_id, "sid": sid, "model": "synthetic",
                    "url": "http://synthetic.invalid", "api_key": None, "api_keys": [],
                    "concurrency": source["concurrency"], "requests": 2,
                    "io_in_tok_target": source["input_tokens"], "io_out_tok": source["output_tokens"],
                    "prompt_file": str(directory / "data" / "prompts.txt"), "baseline": source}
            (directory / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            (directory / "run.py").write_text(
                "import sys\nfrom pathlib import Path\n"
                "HERE=Path(__file__).resolve().parent\n"
                "sys.path.insert(0,str(HERE.parent.parent/'lib'))\n"
                "from scenario_entry import main\n"
                "main(HERE)\n", encoding="utf-8")
            scenes.append({"scenario_id": sid, "input_tokens": source["input_tokens"],
                           "output_tokens": source["output_tokens"], "concurrency": source["concurrency"],
                           "requests": 2, "plan": f"scenarios/{sid}/plan.json"})
        contract = {"run_id": run_id, "scope": "synthetic", "total_planned_requests": 4,
                    "target": {"chat_url": "http://synthetic.invalid", "model": "synthetic"},
                    "execution": {"mode": "synthetic", "scenario_order": [s["scenario_id"] for s in scenes],
                                  "cooldown_s": 0, "max_scenario_seconds": 30},
                    "scenarios": scenes}
        (root / "run_contract.json").write_text(json.dumps(contract), encoding="utf-8")
        datasets = [{"scenario_id": s["scenario_id"],
                     "sha256": sha(root / "scenarios" / s["scenario_id"] / "data" / "prompts.txt")}
                    for s in scenes]
        (root / "prepared.ok").write_text(json.dumps({"run_id": run_id, "datasets": datasets,
                                                      "contract_sha256": sha(root / "run_contract.json")}),
                                          encoding="utf-8")
        return root

    def run_queue(self, root, resume=False):
        env = dict(os.environ, JD_SYNTHETIC_TEST="1")
        command = [sys.executable, str(root / "run_queue.py"), "--root", str(root)]
        if resume:
            command.append("--resume")
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(0, result.returncode, result.stdout + "\n" + result.stderr)
        return json.loads((root / "run_state.json").read_text(encoding="utf-8"))

    def test_two_scenarios_and_two_runs_are_isolated_and_resumable(self):
        with tempfile.TemporaryDirectory() as temp:
            roots = [self.make_root(temp, "JD-SYNTH-RUN-A"), self.make_root(temp, "JD-SYNTH-RUN-B")]
            for root in roots:
                state = self.run_queue(root)
                self.assertEqual("completed", state["status"])
                self.assertEqual(2, len(state["completed"]))
                report_log = (root / "logs" / "report.log").read_text(encoding="utf-8") if (root / "logs" / "report.log").exists() else "missing report.log"
                self.assertTrue((root / "jd_baseline_report.md").exists(), report_log)
                attempts = sorted(root.glob("scenarios/*/attempts/attempt-*"))
                self.assertEqual(2, len(attempts))
                dbs = sorted(root.glob("scenarios/*/attempts/*/results/**/benchmark_data.db"))
                self.assertEqual(2, len(dbs))
                self.assertEqual(2, len({str(p) for p in dbs}))
                for db in dbs:
                    self.assertNotIn("RUN-B" if "RUN-A" in str(root) else "RUN-A", str(db))
                # 幂等恢复只核验并跳过，不创建额外套利attempt或复测请求。
                self.run_queue(root, resume=True)
                self.assertEqual(2, len(list(root.glob("scenarios/*/attempts/attempt-*"))))


if __name__ == "__main__":
    unittest.main(verbosity=2)
