# -*- coding: utf-8 -*-
"""离线自检：不连接生产网关，不加载凭据；python offline_test.py。"""
from __future__ import annotations

import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import core
from calibrate import calibrate
from config import CACHE_VARIANTS, SCENARIOS, TAIL, TOPICS
from core import allocate_keys, aggregate, build_messages, empty_trace, stream_chat
from runner import (cache_comparison, concurrency_ladder, finalize_cache_comparison,
                    render_markdown, run_scenario, runtime_for, valid_existing)
from reporting import panel


def trace(index=0, error=None, status=200, cached=900, ttft=1000.0, tpot=10.0,
          output_tokens=8192):
    row = empty_trace(index)
    row.update(success=not error, error=error, http_status=status,
               prompt_tokens=1000, completion_tokens=output_tokens, cached_tokens=cached,
               cache_usage_observed=True, usage_complete=True, done_seen=True,
               finish_reason="length", ttft_ms=ttft, wall_ms=ttft + tpot * 99, tpot_ms=tpot)
    return row


def offline_trace(index=0, key_index=0, **kwargs):
    """旧同步Mock也提供执行器分配的Key和真实非零时间窗。"""
    started = time.time()
    row = trace(index, **kwargs)
    row.update(key_index=key_index, phase="measurement", start_ts=started,
               end_ts=started + .002)
    return row


class MockHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.request_count += 1
        if self.server.mode == "failure":
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"offline 503"}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        max_tokens = body["max_tokens"]
        for text in ("离线", "首包"):
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode() + b"\n\n")
            self.wfile.flush()
            time.sleep(.01)
        tokens = len(body["messages"][0]["content"]) * 2 + 80
        usage = {"prompt_tokens": tokens, "completion_tokens": max_tokens,
                 "prompt_tokens_details": {"cached_tokens": int(tokens * .91)}}
        for data in ({"choices": [{"delta": {}, "finish_reason": "length"}]},
                     {"usage": usage}):
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *args):
        pass


class OfflineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), MockHandler)
        cls.server.mode = "success"
        cls.server.request_count = 0
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1/chat/completions"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        core._Encoding = AsciiEncoding()
        core._body.cache_clear()
        self.server.mode = "success"

    def test_spec_and_guard(self):
        self.assertEqual(concurrency_ladder(), [1, 2, 4, 8, 16, 32, 64, 128, 256])
        self.assertEqual(concurrency_ladder(256, 128, 2), [1, 2, 4, 8, 16, 32, 64, 128, 256])
        self.assertEqual(concurrency_ladder(256, 128, 5)[-2:], [256, 512])
        self.assertEqual(allocate_keys(["a", "b"], 256, 128)[1], [128, 128])
        self.assertEqual(allocate_keys(list("abcde"), 8, 128)[1], [2] * 4)
        io = [(s["input_tokens"], s["output_tokens"], s["ttft_limit_ms"]) for s in SCENARIOS]
        self.assertEqual(io, [(512, 8192, 5000), (4096, 1024, 3000), (7168, 2048, 7500),
                              (40960, 200, 25000), (100000, 1024, None), (40960, 200, 15000),
                              (100000, 1024, None)])
        self.assertTrue(all(s["model"] == "Kimi-K3.1-Pro" for s in SCENARIOS))
        self.assertEqual([s["level"] for s in SCENARIOS],
                         ["L0", "L0", "L0", "L0", "L1", "L0", "L0"])
        for invalid in ((0, 128, 1), (256, 0, 1), (256, 128, 0, 256), (256, 128, 1, -1)):
            with self.assertRaises(ValueError):
                concurrency_ladder(*invalid)

    def test_offline_mode_rejects_non_loopback_endpoint(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "runtime.json")
            expected = os.path.join(root, "results")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump({"url": "http://example.invalid", "api_keys": ["offline"]}, stream)
            args = type("Args", (), {"config": path, "allow_offline": True,
                                    "expected_remote_root": expected,
                                    "results_dir": expected})()
            with self.assertRaises(ValueError):
                runtime_for(args, SCENARIOS)

    def test_prefix_is_ninety_percent(self):
        runtime = {"prefix_ratio": .90, "cache_warmups": 4, "topics": TOPICS, "tail": TAIL,
                   "inputs": {"S6": {"prefix_ratio": .90, "input_scale": 1.0,
                                     "calibration": {"generation_sha256": ""}}}}
        msgs = core.calibration_probes(SCENARIOS[5], runtime)
        full = msgs[0][0]["content"]
        other = msgs[1][0]["content"]
        self.assertNotEqual(full, other)
        entry = runtime["inputs"]["S6"]
        prefix = core._body(int(SCENARIOS[5]["input_tokens"] * .9),
                            20261123, tuple(TOPICS))
        self.assertTrue(full.startswith(prefix))
        self.assertEqual(int(core.token_count(full) * .9), core.token_count(prefix))
        self.assertNotEqual(full[len(prefix):], other[len(prefix):])
        warmups = core._warmup_messages(SCENARIOS[5], runtime)
        self.assertEqual(len(warmups), runtime["cache_warmups"])
        self.assertEqual(len({message[0]["content"][len(prefix):] for message in warmups}),
                         CACHE_VARIANTS)
        self.assertEqual(warmups[:2], msgs)

    def test_success_boundary_and_infra(self):
        for success_count, errors_count, concurrency in [(4, 0, 1), (8, 0, 2), (36, 4, 10)]:
            total = concurrency * 4
            rows = ([trace(i, tpot=10.0) for i in range(success_count)] +
                    [trace(success_count + i, error="http_4xx", status=429)
                     for i in range(errors_count)])
            summary = aggregate(rows, SCENARIOS[0], concurrency, 5.0)
            self.assertEqual(summary["success_pct"], success_count * 100.0 / total)
        with self.assertRaises(ValueError):
            aggregate([trace(i) for i in range(10)], SCENARIOS[0], 2, 5.0)
        self.assertFalse(aggregate([trace(i) for i in range(36)] + [
            trace(i, error="http_4xx", status=429) for i in range(4)], SCENARIOS[0], 10, 5.0)["stop_trigger"])
        self.assertTrue(aggregate([trace(i) for i in range(35)] + [
            trace(i, error="http_4xx", status=429) for i in range(5)], SCENARIOS[0], 10, 5.0)["stop_trigger"])
        self.assertTrue(aggregate([trace(i) for i in range(4)], SCENARIOS[0], 1, 5.0)["tier_pass"])
        wrong_latency = [trace(i, ttft=SCENARIOS[0]["ttft_limit_ms"], tpot=49.0) for i in range(4)]
        self.assertFalse(aggregate(wrong_latency, SCENARIOS[0], 1, 5.0)["tier_pass"])
        self.assertFalse(aggregate([trace(i) for i in range(4)], SCENARIOS[0], 1, 5.0)["stop_trigger"])
        self.assertFalse(aggregate([trace(i, error="timeout" if i == 0 else None) for i in range(4)],
                                   SCENARIOS[0], 1, 5.0)["infrastructure_clean"])
        self.assertTrue(aggregate([trace(i, error="http_4xx", status=429 if i == 0 else 200)
                                   for i in range(4)], SCENARIOS[0], 1, 5.0)["stop_trigger"])
        infra_failure = aggregate([trace(0, error="http_5xx", status=503)] +
                                  [trace(i) for i in range(1, 40)], SCENARIOS[0], 10, 5.0)
        self.assertEqual(infra_failure["success_pct"], 97.5)
        self.assertFalse(infra_failure["stop_trigger"])
        self.assertFalse(infra_failure["tier_pass"])
        self.assertEqual(infra_failure["http_5xx_count"], 1)

    def test_cache_measurement(self):
        rows = [trace(i, output_tokens=200) for i in range(4)]
        self.assertEqual(aggregate(rows, SCENARIOS[5], 1, 5.0)["kv_cache_hit_pct"], 90.0)
        rows[0]["cached_tokens"] = 0
        summary = aggregate(rows, SCENARIOS[5], 1, 5.0)
        self.assertAlmostEqual(summary["kv_cache_hit_pct"], 67.5)
        self.assertFalse(summary["tier_pass"])
        rows[0]["cached_tokens"] = None
        rows[0]["cache_usage_observed"] = False
        self.assertFalse(aggregate(rows, SCENARIOS[5], 1, 5.0)["tier_pass"])

    def test_stream_and_http_errors(self):
        self.server.mode = "success"
        out = stream_chat(self.url, "offline-key", "Kimi-K3.1-Pro",
                          build_messages(SCENARIOS[0], 0, TOPICS, TAIL), 1024, 30)
        self.assertTrue(out["success"])
        self.assertEqual(out["completion_tokens"], 1024)
        self.assertEqual(out["cached_tokens"], 1024 * 0 + int(out["prompt_tokens"] * .91))
        self.assertEqual(out["response_sha256"], __import__("hashlib").sha256("离线首包".encode()).hexdigest())
        self.server.mode = "failure"
        err = stream_chat(self.url, "offline-key", "Kimi-K3.1-Pro", [], 1, 30)
        self.assertFalse(err["success"])
        self.assertEqual(err["http_status"], 503)
        self.assertEqual(err["error"], "http_5xx")

    def test_one_token_empty_probe_is_calibration_only(self):
        chunks = {"stream": [b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n',
                             b'data: {"usage":{"prompt_tokens":363,"completion_tokens":1}}\n\n',
                             b"data: [DONE]\n\n"]}
        response = mock.MagicMock()
        response.status = 200
        response.read1.side_effect = chunks["stream"] + [b""]
        response.__enter__.return_value = response
        with mock.patch("urllib.request.urlopen", return_value=response):
            row = stream_chat(self.url, "offline", "Kimi-K3.1-Pro", [], 1, 30)
        self.assertTrue(row["success"], row)
        self.assertIsNone(row["error"])
        response.read1.side_effect = chunks["stream"] + [b""]
        with mock.patch("urllib.request.urlopen", return_value=response):
            formal = stream_chat(self.url, "offline", "Kimi-K3.1-Pro", [], 200, 30)
        self.assertFalse(formal["success"])
        self.assertEqual(formal["error"], "empty_content")

    def test_stream_full_tiers_and_calibration(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["id"]), tempfile.TemporaryDirectory() as root:
                runtime = {"url": self.url, "api_keys": ["offline"], "topics": TOPICS, "tail": TAIL,
                           "prefix_ratio": .90, "cache_warmups": 4, "results_dir": root,
                           "inputs": {scenario["id"]: {"input_scale": 1.0, "prefix_ratio": .90}}}
                out = core.run_tier(scenario, runtime, 1)
                self.assertTrue(out["summary"]["tier_pass"])
                self.assertEqual(out["summary"]["avg_output_tokens"], scenario["output_tokens"])
                self.assertEqual(out["warmup_count"], 4 if scenario["prefix_cache_target_pct"] else 0)
                meta, rows = core.read_audit(os.path.join(root, scenario["id"], "c1", "requests.db"))
                self.assertEqual(len(rows), len([t for t in rows if t["phase"] == "measurement"]) + out["warmup_count"])
                if scenario["prefix_cache_target_pct"]:
                    self.assertTrue(all(r["prompt_tokens"] == rows[0]["prompt_tokens"] for r in rows))

    def test_tier_requests_audit_and_resume(self):
        for scenario in (SCENARIOS[0], SCENARIOS[5]):
            with tempfile.TemporaryDirectory() as root:
                directory = os.path.join(root, "results")
                os.makedirs(directory, exist_ok=True)
                runtime = {"url": "mock://", "api_keys": ["a", "b"], "topics": TOPICS,
                           "tail": TAIL, "prefix_ratio": .90, "cache_warmups": 4,
                           "results_dir": root, "cooldown_s": 0, "allow_offline": True,
                           "inputs": {scenario["id"]: {"scenario_id": scenario["id"],
                                                       "input_scale": 1.0, "prefix_ratio": .90,
                                                       "seed": 20261123}}}
                calls = []
                runtime["cache_warmups"] = 4
                def fake(*args, **kw):
                    calls.append(args[6])
                    time.sleep(.002)
                    return offline_trace(args[6], args[7], ttft=100.0, tpot=10.0,
                                 cached=int(args[3][0]["content"] == "unused") * 900,
                                 output_tokens=scenario["output_tokens"])
                first = run_scenario(scenario, runtime, [1, 2], fake)
                self.assertEqual([x["summary"]["expected_requests"] for x in first["tiers"]], [4, 8])
                self.assertEqual(sum(x["audit_rows"] for x in first["tiers"]),
                                 20 if scenario["number"] == 6 else 12)
                self.assertEqual(len(calls), 20 if scenario["number"] == 6 else 12)
                second = run_scenario(scenario, runtime, [1, 2], fake)
                self.assertEqual(len(calls), 20 if scenario["number"] == 6 else 12)
                self.assertEqual(second["completed_tiers"], [1, 2])
                self.assertIsNotNone(valid_existing(scenario, runtime, 1))
                result_path = os.path.join(root, scenario["id"], "c1", "result.json")
                with open(result_path, encoding="utf-8") as stream:
                    original = json.load(stream)
                try:
                    damaged = dict(original, summary=dict(original["summary"], success_pct=1.0))
                    core.atomic_json(result_path, damaged)
                    with self.assertRaisesRegex(RuntimeError, "回放"):
                        valid_existing(scenario, runtime, 1)
                    damaged = dict(original, completed=False)
                    core.atomic_json(result_path, damaged)
                    with self.assertRaisesRegex(RuntimeError, "complete"):
                        valid_existing(scenario, runtime, 1)
                finally:
                    core.atomic_json(result_path, original)

    def test_failure_stops_only_success_threshold(self):
        with tempfile.TemporaryDirectory() as root:
            runtime = {"url": "mock://", "api_keys": ["a"], "topics": TOPICS, "tail": TAIL,
                       "prefix_ratio": .90, "cache_warmups": 4, "results_dir": root,
                       "cooldown_s": 0, "allow_offline": True,
                       "inputs": {"S2": {"input_scale": 1.0, "prefix_ratio": .90}}}
            def fake(*args, **kw):
                return offline_trace(args[6], args[7], error="http_4xx" if args[6] == 7 else None,
                             output_tokens=SCENARIOS[1]["output_tokens"])
            result = run_scenario(SCENARIOS[1], runtime, [1, 2, 4], fake)
            self.assertEqual(result["completed_tiers"], [1, 2])
            self.assertEqual(result["stopped_at"], 2)
            self.assertEqual(result["result"], "不达标")

    def test_success_stop_boundary_and_latency_does_not_stop(self):
        for scenario_index in (0, 3, 5, 6):
            scenario = SCENARIOS[scenario_index]
            for success_count, expected_stop in ((36, False), (35, True)):
                with self.subTest(s=scenario["id"], success=success_count):
                    with tempfile.TemporaryDirectory() as root:
                        runtime = {"url": "mock://", "api_keys": ["a"], "topics": TOPICS, "tail": TAIL,
                                   "prefix_ratio": .90, "cache_warmups": 4, "results_dir": root,
                                   "cooldown_s": 0, "allow_offline": True,
                                   "inputs": {scenario["id"]: {"input_scale": 1.0, "prefix_ratio": .90}}}
                        def boundary(*args, **kw):
                            index = args[6]
                            failed_tier = index < 40 and index >= success_count
                            error = "http_4xx" if failed_tier else None
                            return offline_trace(index, args[7], error=error, output_tokens=scenario["output_tokens"])
                        result = run_scenario(scenario, runtime, [10, 16], boundary)
                        self.assertEqual(result.get("stopped_at"), 10 if expected_stop else None)
                        self.assertEqual(result["completed_tiers"], [10] if expected_stop else [10, 16])
                        self.assertEqual(result["tiers"][0]["summary"]["success_pct"],
                                         success_count * 100.0 / 40)
        with tempfile.TemporaryDirectory() as root:
            runtime = {"url": "mock://", "api_keys": ["a"], "topics": TOPICS, "tail": TAIL,
                       "prefix_ratio": .90, "cache_warmups": 4, "results_dir": root,
                       "cooldown_s": 0, "allow_offline": True,
                       "inputs": {"S2": {"input_scale": 1.0, "prefix_ratio": .90}}}
            def slow(*args, **kw):
                return offline_trace(args[6], args[7], ttft=4000.0, output_tokens=SCENARIOS[1]["output_tokens"])
            result = run_scenario(SCENARIOS[1], runtime, [1, 2], slow)
            self.assertEqual(result["completed_tiers"], [1, 2])
            self.assertNotIn("stopped_at", result)
            self.assertEqual(result["result"], "不达标")
            resumed = run_scenario(SCENARIOS[1], runtime, [1, 2, 4], slow)
            self.assertEqual(resumed["tiers"], result["tiers"])

    def test_cache_scenarios_inherit_same_tier_requirements(self):
        for cached_index, baseline_index in ((5, 3), (6, 4)):
            cached, baseline = SCENARIOS[cached_index], SCENARIOS[baseline_index]
            good = aggregate([trace(i, ttft=1000.0, output_tokens=cached["output_tokens"])
                              for i in range(4)], cached, 1, 5.0)
            reference = aggregate([trace(i, ttft=1000.0, output_tokens=baseline["output_tokens"])
                                   for i in range(4)], baseline, 1, 5.0)
            self.assertTrue(good["tier_pass"])
            self.assertTrue(reference["tier_pass"])
            current = {"scenario_definition": cached,
                       "input_contract": {"input_scale": 1.0, "seed": 20261123},
                       "tiers": [{"concurrency": 1, "summary": good}]}
            original = {"scenario_id": baseline["id"], "scenario_definition": baseline,
                        "input_contract": {"input_scale": 1.0, "seed": 20261123},
                        "tiers": [{"concurrency": 1, "summary": reference}]}
            benefit = cache_comparison(current, original)
            self.assertTrue(benefit[0]["baseline_contract_pass"])
            self.assertTrue(benefit[0]["cached_requirement_pass"])
            self.assertEqual(benefit[0]["baseline_ttft_limit_ms"], baseline["ttft_limit_ms"])
            self.assertEqual(benefit[0]["baseline_tpot_limit_ms"], baseline["tpot_limit_ms"])
            self.assertEqual(benefit[0]["baseline_success_min_pct"], 90.0)
            self.assertIsNone(current["tiers"][0]["summary"]["itl_avg_ms"])
        current["tiers"][0]["summary"] = dict(good, success_pct=89.0)
        self.assertFalse(cache_comparison(current, original)[0]["cached_requirement_pass"])

    def test_cache_acceptance_includes_inherited_contract(self):
        for cached_index, baseline_index in ((5, 3), (6, 4)):
            cached, baseline = SCENARIOS[cached_index], SCENARIOS[baseline_index]
            good = aggregate([trace(i, ttft=1000.0, output_tokens=cached["output_tokens"])
                              for i in range(4)], cached, 1, 5.0)
            original_good = aggregate([
                trace(i, ttft=1000.0, output_tokens=baseline["output_tokens"])
                for i in range(4)], baseline, 1, 5.0)
            current = {"scenario_definition": cached, "result": "待继承核验",
                       "scenario_name": cached["name"], "max_pass_concurrency": None,
                       "input_contract": {"input_scale": 1.0, "seed": 20261123},
                       "tiers": [{"concurrency": 1, "summary": good}]}
            original = {"scenario_id": baseline["id"], "scenario_definition": baseline,
                        "input_contract": {"input_scale": 1.0, "seed": 20261123},
                        "tiers": [{"concurrency": 1, "summary": original_good}]}
            finalize_cache_comparison(current, original)
            self.assertTrue(current["inheritance_pass"])
            self.assertEqual(current["result"], "达标")
            baseline_bad = {"scenario_id": baseline["id"], "scenario_definition": baseline,
                            "input_contract": {"input_scale": 1.0, "seed": 20261123},
                            "tiers": [{"concurrency": 1, "summary": dict(original_good,
                                                                        tpot_avg_ms=60.0,
                                                                        tier_pass=False)}]}
            finalize_cache_comparison(current, baseline_bad)
            self.assertTrue(current["inheritance_pass"])
            self.assertEqual(current["result"], "达标")
            self.assertIn("基准档未达标", current["cache_comparison_status"])
            inherited_bad = dict(good, tpot_avg_ms=50.0)
            finalize_cache_comparison(dict(current, result="待继承核验", tiers=[
                {"concurrency": 1, "summary": inherited_bad}]), original)
            current["result"] = "待继承核验"
            current["tiers"] = [{"concurrency": 1, "summary": inherited_bad}]
            finalize_cache_comparison(current, original)
            self.assertFalse(current["inheritance_pass"])
            self.assertEqual(current["result"], "不达标")
            current["result"] = "待继承核验"
            finalize_cache_comparison(current, dict(original, tiers=[]))
            self.assertEqual(current["result"], "不达标")
            self.assertIn("缺少同档完整审计", current["cache_comparison_status"])
            self.assertIn(baseline["id"], render_markdown([current]))

    def test_real_suite_report_preserves_cache_base_and_empty_failure(self):
        source = Path(__file__).parent / "remote_results" / "results"
        if not source.is_dir():
            self.skipTest("真实结果镜像未拉取时仅运行通用离线回归")
        results = json.loads((source / "suite_summary.json").read_text(encoding="utf-8"))["results"]
        lookup = {result["scenario_id"]: result for result in results}
        for result in results:
            compare_to = result["scenario_definition"].get("compare_to")
            if compare_to:
                finalize_cache_comparison(result, lookup[compare_to])
        text = render_markdown(results)
        for result in results:
            text = render_markdown([result])
            expected = result["scenario_definition"].get("compare_to")
            if expected:
                self.assertIn(f"继承准出：{expected}", text)
            else:
                self.assertNotIn("继承准出：", text)
                if result.get("cache_comparison_status"):
                    self.assertNotIn(result["cache_comparison_status"], text)
        text = render_markdown(results)
        self.assertEqual(text.count("继承准出："), 2)
        self.assertIn("继承准出：S4", text)
        self.assertIn("继承准出：S5", text)
        self.assertNotIn("| S5 | 25000", text)
        self.assertEqual(text.count("错误分布："),
                         sum(sum(tier["summary"]["errors"].values()) > 0
                             for result in results for tier in result["tiers"]))
        self.assertIn("仍按失败计，不计入TTFT/TPOT性能均值", text)
        self.assertIn("无实测缓存收益", text)
        with self.assertRaises(ValueError):
            finalize_cache_comparison(results[0], results[3])

    def test_offline_runner_all_and_reports(self):
        with tempfile.TemporaryDirectory() as root:
            results = os.path.join(root, "results")
            config = os.path.join(root, "runtime.json")
            with open(config, "w", encoding="utf-8") as stream:
                json.dump({"url": self.url, "api_keys": ["offline"], "cooldown_s": 0,
                           "concurrency_cap": 1, "prefix_ratio": .90, "cache_warmups": 4}, stream)
            command = [sys.executable, os.path.join(str(Path(__file__).parent), "runner.py"),
                       "--all", "--config", config, "--results-dir", results, "--allow-offline"]
            run = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout[-12000:])
            with open(os.path.join(results, "suite_summary.json"), encoding="utf-8") as stream:
                suite = json.load(stream)
            self.assertEqual([row["result"] for row in suite["results"]], ["达标"] * 7)
            self.assertTrue(all(row["inheritance_pass"] for row in suite["results"]
                                if row["scenario_definition"].get("compare_to")))
            for name in ("report.md", "prod_metrics_19.md"):
                with open(os.path.join(results, name), encoding="utf-8") as stream:
                    text = stream.read()
                self.assertIn("移动性能测试要求", text)
                if name == "report.md":
                    self.assertIn("最高全门槛达标并发", text)
                    self.assertIn("继承准出核验", text)
                else:
                    self.assertIn("平均 TPOT", text)
            resume_command = [arg for arg in command if arg != "--all"] + ["--scenario", "6,7"]
            rerun = subprocess.run(resume_command, text=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, timeout=120)
            self.assertEqual(rerun.returncode, 0, rerun.stdout[-12000:])
            with open(os.path.join(results, "S6", "summary.json"), encoding="utf-8") as stream:
                cached = json.load(stream)
            self.assertEqual(cached["completed_tiers"], [1])
            self.assertTrue(cached["inheritance_pass"])
            self.assertIsNotNone(cached["cache_benefit"])
            self.assertIn("汇总：", run.stdout)

    def test_calibrate_and_report(self):
        with tempfile.TemporaryDirectory() as root:
            runtime = {"url": "mock://", "api_keys": ["a"], "results_dir": root,
                       "allow_offline": True, "input_tolerance_pct": 5.0}
            probe_counter = [0]
            def fake_probe(*args, **kw):
                probe_counter[0] += 1
                row = trace(probe_counter[0] - 1)
                row["prompt_tokens"] = len(args[3][0]["content"])
                return row
            with mock.patch("core.calibration_probes", side_effect=lambda scenario, current: [[{
                    "role": "user", "content": "x" * int(128 * current["inputs"][scenario["id"]]["input_scale"])
            }]]), mock.patch("calibrate.calibration_probes", side_effect=lambda scenario, current: [[{
                    "role": "user", "content": "x" * int(128 * current["inputs"][scenario["id"]]["input_scale"])
            }]]):
                calibrate(runtime, fake_probe, rounds=6)
            self.assertTrue(all(r["status"] == "pass" for r in runtime["calibration"].values()))
            self.assertTrue(all(r["final_input_scale"] == r["target_input_tokens"] / 128.0
                                for r in runtime["calibration"].values()))
            self.assertTrue(all(r["generation_sha256"] for r in runtime["calibration"].values()))
            contract = {"input_scale": 320.0, "prefix_ratio": .9, "seed": 20261123}
            cached, baseline_scenario = SCENARIOS[5], SCENARIOS[3]
            current = {"scenario_definition": cached, "config": {"prefix_ratio": .9},
                       "input_contract": contract, "tiers": [{"concurrency": 2,
                           "summary": aggregate([trace(i, ttft=8000, output_tokens=200) for i in range(8)],
                                                cached, 2, 5.0)}]}
            baseline = {"scenario_id": "S4", "scenario_definition": baseline_scenario,
                        "config": {"prefix_ratio": .9}, "input_contract": contract,
                        "tiers": [{"concurrency": 2, "summary": aggregate(
                            [trace(i, ttft=10000, tpot=25, output_tokens=200) for i in range(8)],
                            baseline_scenario, 2, 5.0)}]}
            benefit = cache_comparison(current, baseline)
            self.assertEqual(benefit[0]["ttft_reduction_pct"], 20.0)
            self.assertIn("缓存收益", render_markdown([dict(cache_benefit=benefit,
                                                             **current_result())]))
            self.assertIsNone(cache_comparison(current, dict(baseline, scenario_id="S5")))

    def test_input_evidence_and_production_panel(self):
        scenario = dict(SCENARIOS[5])
        scenario["output_tokens"] = 200
        runtime = {"topics": TOPICS, "tail": TAIL, "inputs": {"S6": {
            "input_scale": 1.0, "prefix_ratio": .90, "generation_sha256": "invalid"
        }}}
        with self.assertRaises(ValueError):
            core._build_tier_messages(scenario, 4, runtime)
        rows = [trace(i, error="timeout") for i in range(4)]
        for row in rows:
            row.update(success=False, error="timeout", usage_complete=False,
                       cache_usage_observed=False, cached_tokens=None, ttft_ms=None, tpot_ms=None)
        self.assertEqual(aggregate(rows, scenario, 1, 5.0)["success_pct"], 0.0)
        values = panel({"summary": aggregate([trace(i) for i in range(4)], SCENARIOS[0], 1, 5.0)})
        self.assertEqual(len(values), 19)
        self.assertEqual(values[:4], [4, 4, 0, 0.0])

    def offline_runtime(self, root, scenario, keys=None):
        scenario = dict(scenario, input_tokens=3)
        return scenario, {"url": "mock://", "api_keys": keys if keys is not None else ["a", "b"], "topics": TOPICS,
                          "tail": TAIL, "prefix_ratio": .90, "cache_warmups": 4,
                          "results_dir": root, "cooldown_s": 0, "allow_offline": True,
                          "inputs": {scenario["id"]: {"input_scale": 1.0, "prefix_ratio": .90}},
                          "key_limit": 128}

    def test_256_pass_extends_to_512_without_claiming_model_limit(self):
        with tempfile.TemporaryDirectory() as root:
            scenario, runtime = self.offline_runtime(root, SCENARIOS[1], list("abcde"))
            runtime.update(concurrency_cap=256, extend_on_pass=True)
            runtime["_offline_simulation"] = core.tier_mock(.001, failure_at=1024)
            result = run_scenario(scenario, runtime, [256])
            self.assertEqual(result["completed_tiers"], [256, 512])
            self.assertEqual(result["tiers"][1]["summary"]["key_worker_counts"], [128] * 4)
            self.assertEqual(result["tiers"][1]["summary"]["observed_concurrency"], 512)
            resumed = run_scenario(scenario, runtime, result["planned_tiers"])
            self.assertEqual(resumed["tiers"], result["tiers"])
            self.assertTrue(resumed["service_boundary_proven"])
            self.assertEqual(resumed["stopped_at"], 512)

    def test_full_256_two_keys_1024_requests_and_replay(self):
        with tempfile.TemporaryDirectory() as root:
            scenario, runtime = self.offline_runtime(root, SCENARIOS[1])
            runtime["_offline_simulation"] = core.tier_mock(.002, stagger=True)
            start = time.monotonic()
            result = core.run_tier(scenario, runtime, 256)
            summary = result["summary"]
            self.assertEqual(summary["total_requests"], 1024)
            self.assertEqual(summary["key_request_counts"], [512, 512])
            self.assertEqual(summary["observed_key_concurrency"], [128, 128])
            self.assertEqual(summary["observed_concurrency"], 256)
            self.assertEqual(summary["key_count"], 2)
            self.assertTrue(summary["concurrency_audit_pass"])
            self.assertIsNotNone(valid_existing(scenario, runtime, 256))
            print("256并发1024请求离线审计耗时", round(time.monotonic() - start, 2), flush=True)

    def test_dynamic_extension_and_resource_boundary(self):
        with tempfile.TemporaryDirectory() as root:
            scenario, runtime = self.offline_runtime(root, SCENARIOS[1], list("abcde"))
            runtime.update(concurrency_cap=8, max_concurrency=0, key_limit=4, extend_on_pass=True)
            runtime["_offline_simulation"] = core.tier_mock(.001)
            result = run_scenario(scenario, runtime, [1, 2, 4, 8])
            self.assertEqual(result["completed_tiers"], [1, 2, 4, 8, 16])
            self.assertEqual(result["next_concurrency"], 32)
            self.assertEqual(result["suite_status"], "stopped_resource")
            self.assertFalse(result["service_boundary_proven"])
            self.assertEqual(result["result"], "达标")
            self.assertIn("模型上限未探明", result["stop_reason"])
            resumed = run_scenario(scenario, runtime, result["planned_tiers"])
            self.assertEqual(resumed["tiers"], result["tiers"])
            self.assertIn("模型上限未探明", render_markdown([result]))
            with self.assertRaises(ValueError):
                allocate_keys(["a", "a"], 2, 128)

    def test_90_percent_keeps_running_and_87_5_stops(self):
        for successes in (36, 35):
            with tempfile.TemporaryDirectory() as root:
                scenario, runtime = self.offline_runtime(root, SCENARIOS[1], ["a"])
                runtime.update(concurrency_cap=10, max_concurrency=20, extend_on_pass=True)
                runtime["_tier_request_count"] = 0
                failures = set()

                async def simulation(messages, scenario, index, key_index, start):
                    import asyncio
                    current = runtime["_current_concurrency"]
                    local_index = index % (current * 4)
                    failed = current == 10 and local_index >= successes
                    if failed:
                        failures.add((current, local_index))
                    await asyncio.sleep(.002)
                    row = core.trace_for_mock(index, key_index, scenario)
                    if failed:
                        row.update(success=False, error="http_4xx")
                    row.update(ttft_ms=1.0, tpot_ms=1.0)
                    return row
                runtime["_offline_simulation"] = simulation
                result = run_scenario(scenario, runtime, [1, 10, 20])
                failure_count = 40 - successes
                self.assertLessEqual(len(failures), failure_count)
                self.assertEqual(result["tiers"][1]["summary"]["success_pct"], successes * 2.5)
                self.assertEqual(result["tiers"][1]["summary"]["tier_pass"], successes == 36)
                if successes == 35:
                    self.assertEqual(result["stopped_at"], 10)
                    self.assertTrue(result["service_boundary_proven"])
                else:
                    self.assertIn(20, result["completed_tiers"])
                    self.assertFalse(result["service_boundary_proven"])

    def test_async_http_fragmented_and_chunked(self):
        import asyncio
        async def one(url, key_index):
            return await core._async_stream_trace(core.request_parameters(
                url, "key" + str(key_index), "Kimi-K3.1-Pro", [], 20),
                "Kimi-K3.1-Pro", 20, 30, 0, key_index)
        async def fragmented(reader, writer):
            await reader.read(8192)
            try:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
                segments = (b'data: {"choices":[{"delta":{"content":"frag',
                            b'ment"}}]}\r\n\r\ndata: {"choices":[{"delta":{},"finish_reason":"length"}]}\r\n\r\n',
                            b'data: {"usage":{"prompt_tokens":20,"completion_tokens":20}}\r\n\r\ndata: [DONE]\r\n\r\n')
                for segment in segments:
                    writer.write(segment)
                    await writer.drain()
                    await asyncio.sleep(.01)
            finally:
                writer.close()
                await writer.wait_closed()
        async def check(port):
            row = await one(f"http://127.0.0.1:{port}/v1/chat/completions", 1)
            self.assertTrue(row["success"], row)
            self.assertEqual(row["response_chars"], 8)
        async def main():
            server = await asyncio.start_server(fragmented, "127.0.0.1", 0)
            await check(server.sockets[0].getsockname()[1])
            server.close()
            await server.wait_closed()
        asyncio.run(main())
        chunks = [b"data", b": [DON", b"E]\r\n"]
        self.assertEqual([len(chunk) for chunk in chunks], [4, 6, 4])
        original = b"".join(("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n" for chunk in chunks) + b"0\r\n\r\n"
        rest, data, ended = core._decode_http_chunks(original)
        self.assertEqual(data, b"data: [DONE]\r\n")
        self.assertTrue(ended)
        self.assertEqual(rest, b"")
        for split in range(1, len(original)):
            first, second = original[:split], original[split:]
            rest, first_data, first_end = core._decode_http_chunks(first)
            rest, second_data, ended = core._decode_http_chunks(rest + second)
            self.assertEqual(first_data + second_data, b"data: [DONE]\r\n", split)
            self.assertFalse(rest)
            self.assertFalse(first_end)
            self.assertTrue(ended)
        self.server.mode = "failure"
        async def error():
            return await one(self.url, 0)
        row = asyncio.run(error())
        self.assertEqual(row["error"], "http_5xx")

    def test_tier_messages_slicing_fingerprint_and_failure_verdict(self):
        scenario, runtime = self.offline_runtime("", SCENARIOS[1])
        scenario["input_tokens"] = 128
        messages = core._build_tier_messages(scenario, 8, runtime)
        self.assertEqual(len(messages[:2]), 2)
        self.assertEqual(len({json.dumps(row, ensure_ascii=False) for row in messages}), 8)
        self.assertEqual(messages.fingerprint(), core._build_tier_messages(
            scenario, 8, runtime).fingerprint())
        cached, cached_runtime = self.offline_runtime("", SCENARIOS[5])
        cached["input_tokens"] = 128
        expanded = core._build_tier_messages(cached, 8, cached_runtime)
        prefix = expanded[0][0]["content"][:expanded[0][0]["content"].find("请求序号")]
        self.assertTrue(prefix)
        self.assertEqual(len(expanded), 8)
        self.assertTrue(all(row[0]["content"].startswith(prefix) for row in expanded))
        self.assertEqual([row[0]["content"] for row in expanded[:4]],
                         [row[0]["content"] for row in expanded[4:]])
        self.assertEqual(core.calibration_probes(cached, cached_runtime)[0][0]["content"],
                         expanded[0][0]["content"])
        summary = aggregate([trace(i, error="http_4xx", status=429) for i in range(4)],
                            scenario, 1, 1.0)
        self.assertFalse("observed_concurrency" in summary)
        self.assertFalse(summary["tier_pass"])
        self.assertTrue(summary["stop_trigger"])
        self.assertIn("成功率低于90.0%", summary["reasons"])

    def test_out_of_order_completion_uses_real_request_windows(self):
        scenario, runtime = self.offline_runtime("", SCENARIOS[1])
        rows = [offline_trace(i) for i in range(8)]
        windows = [(100.0, 100.1), (100.0, 100.1), (100.1, 100.2),
                   (100.2, 100.3), (100.3, 100.4), (100.3, 100.4),
                   (100.2, 100.3), (100.4, 100.5)]
        for index, (start, end) in enumerate(windows):
            rows[index].update(start_ts=start, end_ts=end)
        summary = aggregate(rows, scenario, 2, 2.0)
        self.assertEqual(summary["observed_concurrency"], 2)
        self.assertEqual(summary["observed_key_concurrency"], [2])
        self.assertTrue(summary["concurrency_audit_pass"])
        out_of_order = [rows[index] for index in (5, 3, 6, 1, 4, 0, 7, 2)]
        self.assertEqual(aggregate(out_of_order, scenario, 2, 2.0)["observed_concurrency"], 2)

    def test_async_http_chunked_wire_timeout_and_connection_error(self):
        import asyncio
        async def chunked(reader, writer):
            await reader.read(8192)
            try:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                             b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                chunks = [json.dumps({"choices": [{"delta": {"content": "分段"}}]}),
                          json.dumps({"choices": [{"delta": {}, "finish_reason": "length"}]}),
                          json.dumps({"usage": {"prompt_tokens": 20, "completion_tokens": 20}}),
                          "[DONE]"]
                for item in chunks:
                    payload = ("data: " + item + "\r\n\r\n").encode()
                    for byte in payload:
                        part = bytes([byte])
                        writer.write(b"1\r\n" + part + b"\r\n")
                        await writer.drain()
                writer.write(b"0\r\n\r\n")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
        async def hanging(reader, writer):
            await reader.read(8192)
            await asyncio.sleep(2)
            writer.close()
        async def refused(reader, writer):
            import socket
            import struct
            writer.transport.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            writer.transport.abort()
        async def main():
            server = await asyncio.start_server(refused, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            row = await core._async_stream_trace(core.request_parameters(
                f"http://127.0.0.1:{port}/v1/chat/completions", "offline", "Kimi-K3.1-Pro", [], 20),
                "Kimi-K3.1-Pro", 20, 3, 0, 0)
            self.assertEqual(row["error"], "network_error", row)
            server.close()
            await server.wait_closed()
            server = await asyncio.start_server(chunked, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            row = await core._async_stream_trace(core.request_parameters(
                f"http://127.0.0.1:{port}/v1/chat/completions", "offline", "Kimi-K3.1-Pro", [], 20),
                "Kimi-K3.1-Pro", 20, 3, 0, 0)
            self.assertTrue(row["success"], row)
            self.assertEqual(row["response_chars"], 2)
            server.close()
            await server.wait_closed()
            server = await asyncio.start_server(hanging, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            row = await core._async_stream_trace(core.request_parameters(
                f"http://127.0.0.1:{port}/v1/chat/completions", "offline", "Kimi-K3.1-Pro", [], 20),
                "Kimi-K3.1-Pro", 20, .05, 0, 0)
            self.assertEqual(row["error"], "timeout")
            server.close()
            await server.wait_closed()
            server = await asyncio.start_server(refused, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            row = await core._async_stream_trace(core.request_parameters(
                f"http://127.0.0.1:{port}/v1/chat/completions", "offline", "Kimi-K3.1-Pro", [], 20),
                "Kimi-K3.1-Pro", 20, 2, 0, 0)
            self.assertEqual(row["error"], "network_error", row)
            server.close()
            await server.wait_closed()
        asyncio.run(main())

    def test_remote_bundle_is_self_contained(self):
        if os.environ.get("KIMI_PRO_MOBILE_BUNDLE_TEST"):
            self.skipTest("隔离布局已在父进程核验")
        names = ["config.py", "core.py", "runner.py", "calibrate.py", "reporting.py",
                 "prod_metrics_19.py", "offline_test.py"]
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "isolated"
            target.mkdir()
            for name in names:
                shutil.copy2(Path(__file__).parent / name, target / name)
            env = os.environ.copy()
            env["KIMI_PRO_MOBILE_BUNDLE_TEST"] = "1"
            result = subprocess.run([sys.executable, str(target / "offline_test.py")],
                                    cwd=target, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stdout[-12000:])
            self.assertIn("OK", result.stdout[-12000:])

    def test_model_exact_case(self):
        with mock.patch("urllib.request.urlopen") as req:
            with self.assertRaises(ValueError):
                stream_chat("http://localhost", "offline", "Kimi-k3.1-Pro", [], 1, 1)
            req.assert_not_called()


def current_result():
    return {"scenario_definition": dict(SCENARIOS[5]),
            "scenario_name": SCENARIOS[5]["name"], "tiers": [],
            "max_pass_concurrency": None, "result": "不达标"}


class AsciiEncoding:
    def encode(self, text):
        return list(text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
