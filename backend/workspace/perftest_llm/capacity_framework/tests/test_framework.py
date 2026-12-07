"""Zero-network regression suite. Tests do not connect to a model gateway."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fixtures import complete_evidence_window
from capacity_kit.contracts import (FORMS, PANEL_FIELDS, SLO_PROFILES, STOP_POLICIES, atomic_json,
                                    build_plan, evaluate, load_plan, load_state, plan_hash,
                                    sha_bytes, validate_plan)
from capacity_kit.evidence import aggregate, integrity, read_only, chain_gaps, Audit
from capacity_kit.queue import request_stop, run_queue, status
from capacity_kit.recovery import authorize_reverify
from capacity_kit.report import fixed_report
from capacity_kit.runners import run_task, simulate_reply


def fast_simulate_reply(messages, latency_ms=0.0001, token_attr="input_tokens", token_value=8192,
                        plan=None):
    """Exercise actual requests/SQLite quickly without fabricating tier results."""
    from capacity_kit.runners import request_body_digest
    if plan is None:
        raise ValueError("offline client must bind the exact request plan")
    usage = 8192 if len(messages) <= 2 else 4096
    text = "offline deterministic simulated text; not model output"
    return {"text": text,
            token_attr: token_value if token_attr == "input_tokens" else usage,
            "output_tokens": 1024, "cached_tokens": 0, "cache_evidence_status": "observed",
            "duration_ms": latency_ms, "ttft_ms": 0.00001, "tpot_ms": 0.000001,
            "itl_ms": None, "response_id": "offline-response-deterministic",
            "terminal_observed": True, "finish_reason": "length",
            "raw_response_sha256": sha_bytes(b"offline protocol" + text.encode()),
            "response_text_sha256": sha_bytes(text.encode()),
            "request_sha256": request_body_digest(plan, messages, 1024)}


def sample_config(form="agent", run_id="case", scenario_id="TEST_SCENARIO"):
    slo = {
        "dataset": {"profile_id": "dataset_8k_1k", "unit": "concurrent_requests",
                    "request_ttft_p99_ms": 2000.0, "request_tpot_p99_ms": 80.0,
                    "request_slo_basis": "request_ttft_and_tpot_limits", "task_e2e_p95_ms": 10000.0, "complete_task_success_pct": 99.0,
                    "technical_error_pct": 1.0, "tool_execution": "none",
                    "status": "recommended_test_target_not_signed_business_sla"},
        "agent": {"profile_id": "agent_five_turn_synthetic_context", "unit": "concurrent_sessions",
                  "request_ttft_p99_ms": 1500.0, "request_tpot_p99_ms": 30.0,
                  "request_slo_basis": "request_ttft_and_tpot_limits", "task_e2e_p95_ms": 60000.0, "complete_task_success_pct": 95.0,
                  "technical_error_pct": 1.0, "tool_execution": "simulated_context_only",
                  "status": "recommended_test_target_not_signed_business_sla"},
    }
    return {"scenario_id": scenario_id, "run_id": run_id, "model_key": "TEST_MODEL",
            "model_id": "Exact-Test-Model", "form": form, "slo": slo[form],
            "workload": ({"input_tokens": 8192, "output_tokens": 1024, "turns": 1,
                          "tool_execution": "none", "cache_state": "warm_candidate"} if form == "dataset"
                         else {"turns": 5, "system_scale": 6000, "new_tokens_per_turn": 1024,
                               "output_tokens": 1024, "tool_output_tokens": 1024,
                               "think_time_s": [0.0, 0.0], "tool_execution": "simulated_context_only"}),
            "scan": {"start_concurrency": 128, "step": 32, "end_concurrency": 544,
                     "discard_s": 1, "measure_s": 1, "cooldown_s": 0, "terminal_grace_s": 1},
            "concurrency_guard": {"total_limit": 1024, "per_key_limit": 544, "key_count": 1},
            "execution": {"slo_stop_policy": "observe_and_continue",
                          "transport_failure_policy": "hold_for_reverify", "fallback_enabled": False,
                          "max_reverify_per_tier": 1, "request_timeout_s": 1800,
                          "connect_timeout_s": 30, "operator_confirmation": "I_UNDERSTAND_THIS_CAN_ISSUE_MODEL_REQUESTS"},
            "runtime": {"mode": "simulated"}, "target": {"base_url": "http://simulation.invalid/v1",
                                                           "credential_env": "MODEL_GATEWAY_API_KEY"}}


class FrameworkRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "TEST_SCENARIO" / "case"

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, form="agent", **changes):
        cfg = sample_config(form)
        for top, value in changes.items():
            if isinstance(value, dict):
                cfg[top] = dict(cfg[top], **value)
            else:
                cfg[top] = value
        return build_plan(cfg, self.root)

    def meta(cls_self, conc, breach=False, goodput=100):
        return {"concurrency": conc, "attempt": 0, "metrics": {"raw_total_tpm": float(goodput),
                    "request_slo_goodput_total_tpm": 0.0, "complete_task_goodput_per_min": 0.0},
                "qualification_gaps": [], "complete_window": True, "slo_evaluable": True,
                "slo_compliant": not breach, "slo_violations": [] if not breach else [{"metric": "x"}]}

    def test_exact_example_is_a_scenario_not_measured_history(self):
        plan = self.plan()
        with self.assertRaises(FileNotFoundError):
            run_queue(ROOT / "does-not-exist.json")
        self.assertEqual(plan["scan"]["tiers"], list(range(128, 545, 32)))
        self.assertEqual(plan["simulated_evidence_notice"], "OFFLINE_SIMULATION_NOT_MEASURED")
        self.assertEqual(plan["scan"]["end_concurrency"], 544)

    def test_model_switch_changes_identity_without_state_reuse(self):
        one = self.plan()
        cfg = sample_config(run_id="different")
        cfg["model_id"] = "Other-Exact-Model"
        other = build_plan(cfg, self.root.parent / "different")
        self.assertNotEqual(one["plan_sha256"], other["plan_sha256"])
        self.assertNotEqual(one["results_root"], other["results_root"])

    def test_shared_or_foreign_state_is_refused(self):
        plan = self.plan()
        foreign = build_plan(sample_config(run_id="foreign"), self.root.parent / "foreign")
        state = load_state(foreign, foreign["state_file"])
        atomic_json(plan["state_file"], state)
        with self.assertRaisesRegex(ValueError, "state identity mismatch|state must"):
            load_state(plan, plan["state_file"])
        with self.assertRaises(ValueError):
            load_state(plan, self.root / "elsewhere.json")

    def test_no_silent_guard_clamp_and_step(self):
        with self.assertRaisesRegex(ValueError, "guard"):
            self.plan(concurrency_guard={"per_key_limit": 32})
        with self.assertRaisesRegex(ValueError, "multiple"):
            self.plan(scan={"step": 30})
        with self.assertRaisesRegex(ValueError, "reachable"):
            self.plan(scan={"step": 64})

    def test_no_slo_stop_in_observe_mode(self):
        plan = self.plan()
        rows = [self.meta(conc, breach=True) for conc in (128, 160)]
        self.assertEqual(evaluate(plan, rows)["action"], "run")
        self.assertEqual(evaluate(plan, rows)["concurrency"], 192)

    def test_slo_followup_needs_a_second_full_new_tier(self):
        plan = self.plan(execution={"slo_stop_policy": "stop_after_next_slo_breach"})
        first = evaluate(plan, [self.meta(128, breach=True)])
        self.assertEqual((first["action"], first["concurrency"]), ("run", 160))
        decision = evaluate(plan, [self.meta(128, breach=True), self.meta(160, breach=True)])
        self.assertEqual(decision["action"], "stop_slo_followup")
        self.assertEqual(decision["following_concurrency"], 160)

    def test_dataset_slo_is_independent(self):
        for form in FORMS:
            plan = self.plan(form)
            self.assertEqual(plan["slo"]["profile_id"].startswith(form), True)
            self.assertEqual(plan["form"], form)
        self.assertNotEqual(self.plan("dataset")["slo"], self.plan("agent")["slo"])

    def test_production_agent_think_time_uses_real_delays_without_network(self):
        from capacity_kit import runners
        config = sample_config()
        config["runtime"] = {"mode": "openai_http", "source": {"expected_hostname": "offline-test"}}
        config["workload"]["think_time_s"] = [0.5, 2.0]
        plan = build_plan(config, self.root)
        client = mock.Mock()
        client.plan = plan
        client.stream.side_effect = lambda messages, max_tokens: fast_simulate_reply(messages, plan=plan)
        sleeps = []
        def advance_think_time(duration):
            self.assertEqual(duration, 0.1)
            clock[0] += 3.0
            sleeps.append(duration)
        clock = [0.0]
        with mock.patch.object(runners.random, "uniform", return_value=2.0) as sampled, \
                mock.patch.object(runners.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(runners.time, "sleep", side_effect=advance_think_time):
            task = run_task(plan, 0, 0, 0.0, client=client)
        self.assertEqual(sampled.call_args_list, [mock.call(0.5, 2.0)] * 4)
        self.assertEqual(sleeps, [0.1] * 4)
        self.assertEqual(client.stream.call_count, 5)
        self.assertTrue(task["technically_complete"])
        self.assertEqual(len(task["chain_snapshots"]), 5)

    def test_production_think_time_checks_stop_before_sleeping(self):
        from capacity_kit import runners
        config = sample_config()
        config["runtime"] = {"mode": "openai_http", "source": {"expected_hostname": "offline-test"}}
        config["workload"]["think_time_s"] = [0.5, 2.0]
        plan = build_plan(config, self.root)
        client = mock.Mock()
        client.plan = plan
        client.stream.side_effect = lambda messages, max_tokens: fast_simulate_reply(messages, plan=plan)
        with mock.patch.object(runners.random, "uniform", return_value=2.0), \
                mock.patch.object(runners.time, "monotonic", return_value=0.0), \
                mock.patch.object(runners.time, "sleep") as sleeper:
            task = run_task(plan, 0, 0, 0.0, client=client,
                            stop_check=lambda: client.stream.call_count >= 1)
        self.assertEqual(client.stream.call_count, 1)
        self.assertEqual(task["completed_turns"], 1)
        self.assertTrue(task["user_stopped"])
        self.assertFalse(task["technically_complete"])
        sleeper.assert_not_called()

    def test_goodput_separates_request_limits_from_full_task_e2e(self):
        for form in ("dataset", "agent"):
            with self.subTest(form=form):
                plan = self.plan(form)
                identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                            "run_id": plan["run_id"], "form": form, "model_id": plan["model_id"],
                            "concurrency": 128, "attempt": 0, "issued_at": 1000.0}
                audit_path = Path(plan["results_root"]) / f"goodput-{form}.sqlite"
                audit = Audit(audit_path, identity)
                complete_evidence_window(plan, audit, 128, identity["issued_at"])
                connection = audit.connection
                task_ids = [row[0] for row in connection.execute("SELECT task_id FROM tasks ORDER BY task_id")]
                connection.execute("UPDATE tasks SET e2e_ms=?,task_success=0 WHERE task_id=?",
                                   (plan["slo"]["task_e2e_p95_ms"] + 1, task_ids[0]))
                connection.execute("UPDATE requests SET ttft_ms=?,e2e_ms=? WHERE task_id=?",
                                   (plan["slo"]["request_ttft_p99_ms"] + 1,
                                    plan["slo"]["request_ttft_p99_ms"] + 2, task_ids[1]))
                connection.execute("UPDATE tasks SET task_success=0,request_slo_goodput=0 WHERE task_id=?",
                                   (task_ids[1],))
                connection.execute("UPDATE requests SET tpot_ms=? WHERE task_id=?",
                                   (plan["slo"]["request_tpot_p99_ms"] + 1, task_ids[2]))
                connection.execute("UPDATE tasks SET task_success=0,request_slo_goodput=0 WHERE task_id=?",
                                   (task_ids[2],))
                connection.commit()
                audit.close({"complete": True})
                observed = aggregate(audit_path, plan, 128, 0)
                total = 256 if form == "dataset" else 1280
                expected_gap = []
                self.assertNotIn("request_e2e_p99_ms", plan["slo"])
                self.assertEqual(observed["qualification_gaps"], expected_gap)
                self.assertEqual(observed["metrics"]["raw_total_tpm"],
                                 total * (8192 + 1024) * 60)
                self.assertEqual(observed["metrics"]["request_slo_goodput_total_tpm"],
                                 (total - 2 * plan["workload"]["turns"]) * (8192 + 1024) * 60)
                self.assertEqual(observed["metrics"]["complete_task_goodput_total_tpm"],
                                 (total - 3 * plan["workload"]["turns"]) * (8192 + 1024) * 60)
                for field, over_limit in (("ttft_ms", "request_ttft_p99_ms"),
                                           ("tpot_ms", "request_tpot_p99_ms")):
                    rejected_path = Path(plan["results_root"]) / f"{form}-{field}.sqlite"
                    rejected = Audit(rejected_path, identity)
                    complete_evidence_window(plan, rejected, 128, identity["issued_at"])
                    task_ids = [row[0] for row in rejected.connection.execute(
                        "SELECT task_id FROM tasks ORDER BY task_id")]
                    rejected.connection.execute(
                        f"UPDATE requests SET {field}=?,e2e_ms=?",
                        (plan["slo"][over_limit] + 1, plan["slo"][over_limit] + 2))
                    rejected.connection.execute(
                        "UPDATE tasks SET task_success=0,request_slo_goodput=0")
                    rejected.connection.commit()
                    rejected.close({"complete": True})
                    single = aggregate(rejected_path, plan, 128, 0)
                    expected_gap = []
                    self.assertEqual(single["qualification_gaps"], expected_gap)
                    self.assertEqual(single["metrics"]["request_slo_goodput_total_tpm"], 0)
                    self.assertEqual(single["metrics"]["complete_task_goodput_total_tpm"], 0)

    def test_cache_unknown_and_contradictory_success_facts_are_rejected(self):
        for kind in ("unknown", "contradiction", "diagnostic_identity"):
            with self.subTest(kind=kind):
                plan = self.plan("dataset")
                identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                            "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                            "concurrency": 128, "attempt": 0, "issued_at": 1000.0}
                audit_path = Path(plan["results_root"]) / f"negative-{kind}.sqlite"
                audit = Audit(audit_path, identity)
                complete_evidence_window(plan, audit, 128, identity["issued_at"])
                connection = audit.connection
                request = connection.execute("SELECT * FROM requests ORDER BY id LIMIT 1").fetchone()
                columns = [row[1] for row in connection.execute("PRAGMA table_info(requests)")]
                request = dict(zip(columns, request))
                if kind == "unknown":
                    connection.execute("UPDATE requests SET cached_tokens=0,cache_evidence_status='unknown'")
                elif kind == "contradiction":
                    connection.execute("UPDATE requests SET terminal_observed=0 WHERE id=?", (request["id"],))
                else:
                    connection.execute("UPDATE requests SET terminal_observed=0,success=0,"
                                       "technical_success=0,error_class='stream_integrity',"
                                       "diagnostic_sha256=?,diagnostic_bytes=1 WHERE id=?",
                                       ("0" * 64, request["id"]))
                connection.commit()
                audit.close({"complete": True})
                expected = "observed cache usage" if kind == "unknown" else (
                    "success contradicts" if kind == "contradiction" else "diagnostic file")
                with self.assertRaisesRegex(ValueError, expected):
                    aggregate(audit_path, plan, 128, 0)

    def test_cache_unknown_is_not_a_zero_hit_and_coverage_is_reported(self):
        plan = self.plan("dataset")
        identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                    "concurrency": 128, "attempt": 0, "issued_at": 1000.0}
        audit_path = Path(plan["results_root"]) / "cache-unknown.sqlite"
        audit = Audit(audit_path, identity)
        complete_evidence_window(plan, audit, 128, identity["issued_at"])
        audit.connection.execute("UPDATE requests SET cache_evidence_status='unknown',cached_tokens=NULL")
        audit.connection.commit()
        audit.close({"complete": True})
        observed = aggregate(audit_path, plan, 128, 0)["metrics"]
        self.assertIsNone(observed["kv_cache_hit_pct"])
        self.assertEqual(observed["cache_unknown_requests"], observed["successful_requests"])
        self.assertEqual(observed["cache_observed_requests"], 0)
        self.assertEqual(observed["cache_coverage_pct"], 0.0)
        self.assertEqual(observed["cache_metric_status"], "unknown")

    def test_valid_local_client_time_is_not_replaced_by_a_fabricated_zero_timestamp(self):
        task = run_task(self.plan("dataset"), 0, 0, 0)
        self.assertGreater(task["request_rows"][0]["started"], 1000000000)
        self.assertGreaterEqual(task["request_rows"][0]["ended"], task["request_rows"][0]["started"])

    def test_five_call_chain_snapshot_is_persisted(self):
        plan = self.plan()
        task = run_task(plan, 0, 0, 0)
        self.assertEqual(task["completed_turns"], 5)
        self.assertEqual(len(task["chain_snapshots"]), 5)
        last = task["chain_snapshots"][-1]["messages"]
        self.assertEqual([row["role"] for row in last], ["user"] + ["assistant", "tool", "user"] * 4)
        self.assertEqual(last[-2]["tool_call_id"], "synthetic-context-5")

    def test_history_with_two_responses_but_one_text_identity_fails(self):
        plan = self.plan()
        task = run_task(plan, 0, 0, 0)
        snapshots = task["chain_snapshots"][-1]["messages"]
        histories = [row for row in snapshots if row["role"] == "assistant"]
        self.assertEqual(len(histories), 4)
        fake_requests = [{"turn": idx, "server_response_id": row["response_id"],
                          "response_text_sha256": row["content_sha256"], "tool_context_kind": "synthetic_context_only"}
                         for idx, row in enumerate(histories, 1)]
        fake_task = {"expected_turns": 5, "completed_turns": 4}
        self.assertEqual(chain_gaps(fake_task, fake_requests, task["chain_snapshots"][:4], plan), [])
        fake_requests[1]["response_text_sha256"] = "0" * 64
        self.assertIn("previous_response_identity_or_text",
                      chain_gaps(fake_task, fake_requests, task["chain_snapshots"][:4], plan))

    def test_hash_excludes_credential(self):
        first = self.plan()
        second = dict(first, api_key="not-a-real-secret")
        self.assertEqual(plan_hash(first), plan_hash(second))

    def test_config_and_offline_client_share_exact_reviewed_profile(self):
        for form, slo in SLO_PROFILES.items():
            self.assertEqual(sample_config(form)["slo"], slo)

    def test_complete_boundary_and_idempotent_reentry(self):
        plan = self.plan()
        atomic_json(Path(plan["state_file"]).parent / "plan.json", plan, new=True)
        first = run_queue(Path(plan["state_file"]).parent / "plan.json", _test_runner=complete_evidence_window)
        self.assertEqual(first["phase"], "completed_boundary")
        state = load_state(plan, plan["state_file"])
        self.assertEqual([row["concurrency"] for row in state["observations"]], list(range(128, 545, 32)))
        for row in state["observations"]:
            audit = Path(plan["results_root"]) / "tiers" / f"c{row['concurrency']}" / "attempt_0" / f"c{row['concurrency']}_a0.sqlite"
            self.assertEqual(integrity(audit), "ok")
            self.assertEqual(row["metrics"]["terminal_tasks"], sum(row["metrics"][x] for x in ("complete_tasks", "partial_or_failed_tasks")))
            self.assertGreater(row["evidence"]["audit_bytes"], 0)
            self.assertEqual(len(row["evidence"]["audit_sha256"]), 64)
        before = (Path(plan["state_file"]).read_bytes(), len(list((Path(plan["results_root"]) / "tiers").rglob("*.sqlite"))))
        second = run_queue(Path(plan["state_file"]).parent / "plan.json")
        self.assertEqual(second["new_model_requests"], 0)
        self.assertEqual(before, (Path(plan["state_file"]).read_bytes(), len(list((Path(plan["results_root"]) / "tiers").rglob("*.sqlite")))))
        report = fixed_report(plan, state)
        self.assertEqual(report["evidence_mode"], "OFFLINE_SIMULATION_NOT_MEASURED")
        self.assertFalse(report["conclusion"]["capacity_limit_proven"])
        self.assertTrue(report["tracks"]["tracks_are_independent"])
        self.assertEqual(state["observations"][-1]["qualification_gaps"], [])
        self.assertEqual(len(PANEL_FIELDS), 19)

    def test_report_csv_and_markdown_share_one_verified_json_version(self):
        import csv
        from capacity_kit.report import generate_reports
        plan = self.plan()
        atomic_json(Path(plan["results_root"]) / "plan.json", plan, new=True)
        result = run_queue(Path(plan["results_root"]) / "plan.json", _test_runner=complete_evidence_window)
        paths = generate_reports(plan, load_state(plan, plan["state_file"]))
        report = json.loads(paths["json"].read_text(encoding="utf-8"))
        self.assertEqual(report["schema"], "llm-capacity-report/v1")
        with paths["csv"].open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(reader.fieldnames[5:], list(PANEL_FIELDS))
            rows = list(reader)
        self.assertEqual(len(rows), len(report["observations"]))
        for csv_row, observation in zip(rows, report["observations"]):
            self.assertEqual(int(csv_row["concurrency"]), observation["concurrency"])
            for field in PANEL_FIELDS:
                expected = observation["metrics"][field]
                if expected is None:
                    self.assertEqual(csv_row[field], "")
                else:
                    self.assertEqual(float(csv_row[field]), float(expected))
        markdown = paths["markdown"].read_text(encoding="utf-8")
        self.assertIn(report["plan_sha256"], markdown)
        self.assertIn("OFFLINE_SIMULATION_NOT_MEASURED", markdown)
        self.assertIn("c544 / a0", markdown)
        self.assertFalse(report["conclusion"]["capacity_limit_proven"])

    def test_failed_partial_tier_does_not_retry_and_single_reverify(self):
        plan = self.plan()
        plan_path = Path(plan["state_file"]).parent / "plan.json"
        atomic_json(plan_path, plan, new=True)
        def fails(*args):
            raise RuntimeError("synthetic execution failure")
        with self.assertRaisesRegex(RuntimeError, "synthetic"):
            run_queue(plan_path, _test_runner=fails)
        state = load_state(plan, plan["state_file"])
        self.assertEqual(state["phase"], "execution_failed")
        self.assertEqual(state["observations"], [])
        with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
            run_queue(plan_path, _test_runner=lambda *args: None)
        self.assertEqual(state["phase"], "execution_failed")
        atomic_json(plan_path, plan)
        auth = authorize_reverify(plan_path, 128, "offline-test", "validated dry-run recovery")
        # Keep the pure replacement-window test independent of a capacity-scan
        # decision; acceptance is read from the real child evidence and plan.
        self.assertEqual(auth["attempt"], 1)
        with self.assertRaisesRegex(RuntimeError, "already issued"):
            authorize_reverify(plan_path, 128, "offline-test", "not allowed twice")
        child_path = Path(plan["results_root"]) / "reverify" / "c128" / "TEST_SCENARIO" / "case" / "plan.json"
        result = run_queue(child_path, _test_runner=complete_evidence_window)
        self.assertEqual(result["observations"], 1)
        child_plan = load_plan(child_path)
        child = load_state(child_plan, child_plan["state_file"])
        self.assertEqual(child["observations"][0]["attempt"], 1)
        self.assertEqual(child_plan["plan_sha256"], auth["reverify_plan_sha256"])
        parent = load_state(plan, plan["state_file"])
        self.assertEqual(parent["observations"], [])
        resumed = run_queue(plan_path, _test_runner=complete_evidence_window)
        self.assertEqual(resumed["observations"], 14)
        parent = load_state(plan, plan["state_file"])
        self.assertEqual(parent["observations"][0]["concurrency"], 128)
        self.assertEqual(parent["observations"][0]["attempt"], 1)
        self.assertTrue(parent["observations"][0]["replacement_window"])
        replay = run_queue(child_path)
        self.assertEqual(replay["status"], "idempotent_terminal")
        self.assertEqual(replay["new_model_requests"], 0)

    def test_chain_gaps_reject_duplicate_assistant_and_misplaced_tool(self):
        plan = self.plan()
        task = {"expected_turns": 5, "completed_turns": 2}
        requests = [{"turn": 1, "server_response_id": "a", "response_text_sha256": "ha"},
                    {"turn": 2, "server_response_id": "b", "response_text_sha256": "hb"}]
        snapshots = [{"call": 1, "messages": [{"role": "user"}]},
                     {"call": 2, "messages": [{"role": "user"},
                       {"role": "assistant", "response_id": "a", "content_sha256": "ha"},
                       {"role": "assistant", "response_id": "a", "content_sha256": "ha"},
                       {"role": "user"}, {"role": "tool", "tool_call_id": "synthetic-context-2"}]}]
        for request in requests:
            request["tool_context_kind"] = "synthetic_context_only"
        gaps = chain_gaps(task, requests, snapshots, plan)
        self.assertIn("agent_role_sequence", gaps)
        self.assertIn("synthetic_tool_position_or_identity", gaps)
        proper = [{"call": 1, "messages": [{"role": "user"}]},
                  {"call": 2, "messages": [{"role": "user"},
                    {"role": "assistant", "response_id": "a", "content_sha256": "ha"},
                    {"role": "user"}, {"role": "tool", "tool_call_id": "synthetic-context-2"}]}]
        self.assertIn("synthetic_tool_position_or_identity", chain_gaps(task, requests, proper, plan))

    def test_state_metric_tampering_is_refused_by_original_evidence_recomputation(self):
        plan = self.plan("dataset")
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        run_queue(plan_path, _test_runner=complete_evidence_window)
        state = json.loads(Path(plan["state_file"]).read_text(encoding="utf-8"))
        state["observations"][0]["metrics"]["total_requests"] += 1
        atomic_json(plan["state_file"], state)
        with self.assertRaisesRegex(ValueError, "original request/task evidence"):
            load_state(plan, plan["state_file"])

    def test_report_displays_cache_provenance_and_both_agent_time_definitions(self):
        plan = self.plan("agent")
        atomic_json(Path(plan["results_root"]) / "plan.json", plan, new=True)
        run_queue(Path(plan["results_root"]) / "plan.json", _test_runner=complete_evidence_window)
        text = (Path(plan["results_root"]) / "report.md").read_text(encoding="utf-8")
        data = json.loads((Path(plan["results_root"]) / "report.json").read_text(encoding="utf-8"))
        for token in ("缓存观测率%", "模型累计耗时 p95 ms", "任务 E2E 含 think-time",
                      "不等于独立服务端 KV 命中认证", "文档 RC"):
            self.assertIn(token, text)
        metrics = data["observations"][0]["metrics"]
        self.assertIn("cache_coverage_pct", metrics)
        self.assertIsNotNone(metrics["model_time_p95_ms"])
        self.assertTrue(metrics["task_e2e_includes_think_time"])

    def test_report_requires_original_diagnostics_before_admission(self):
        plan = self.plan("dataset")
        identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                    "concurrency": 128, "attempt": 0, "issued_at": 1000.0}
        audit_path = Path(plan["results_root"]) / "diagnostic-tampering.sqlite"
        audit = Audit(audit_path, identity)
        complete_evidence_window(plan, audit, 128, identity["issued_at"])
        connection = audit.connection
        columns = [row[1] for row in connection.execute("PRAGMA table_info(requests)")]
        request = dict(zip(columns, connection.execute("SELECT * FROM requests LIMIT 1").fetchone()))
        target = audit_path.parent / "request_diagnostics" / "original.json"
        original = {"schema": "request-diagnostic/v1",
                    "plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": "forged-other-run", "task_id": request["task_id"],
                    "turn": request["turn"], "request_sha256": request["request_sha256"],
                    "error_class": "stream_integrity", "model_id": plan["model_id"]}
        atomic_json(target, original, new=True)
        connection.execute("UPDATE requests SET terminal_observed=0,success=0,"
                           "technical_success=1,error_class='stream_integrity',"
                           "diagnostic_sha256=?,diagnostic_bytes=? WHERE id=?",
                           (__import__("capacity_kit.contracts", fromlist=["sha_file"]).sha_file(target),
                            target.stat().st_size, request["id"]))
        connection.commit()
        audit.close({"complete": True})
        with self.assertRaisesRegex(ValueError, "diagnostic file"):
            aggregate(audit_path, plan, 128, 0)
        # Exercise the opposite boundary in a separate synthetic database;
        # never reopen/overwrite the rejected original evidence database.
        accepted_path = Path(plan["results_root"]) / "diagnostic-valid.sqlite"
        accepted = Audit(accepted_path, identity)
        complete_evidence_window(plan, accepted, 128, identity["issued_at"])
        accepted_request = dict(zip(
            columns, accepted.connection.execute("SELECT * FROM requests LIMIT 1").fetchone()))
        valid = dict(original, run_id=plan["run_id"], task_id=accepted_request["task_id"],
                     request_sha256=accepted_request["request_sha256"])
        accepted_target = accepted_path.parent / "request_diagnostics" / "accepted.json"
        atomic_json(accepted_target, valid, new=True)
        accepted.connection.execute(
            "UPDATE requests SET terminal_observed=0,success=0,technical_success=1,"
            "error_class='stream_integrity',diagnostic_sha256=?,diagnostic_bytes=? WHERE id=?",
            (__import__("capacity_kit.contracts", fromlist=["sha_file"]).sha_file(accepted_target),
             accepted_target.stat().st_size, accepted_request["id"]))
        accepted.connection.commit()
        accepted.close({"complete": True})
        valid_metrics = aggregate(accepted_path, plan, 128, 0)["metrics"]
        self.assertEqual(valid_metrics["failed_requests"], 1)
        self.assertEqual(valid_metrics["error_class_counts"], {"stream_integrity": 1})

    def test_report_requires_all_panel_fields(self):
        required = {"total_requests", "successful_requests", "failed_requests", "error_rate_pct",
                    "request_throughput_per_s", "latency_avg_ms", "latency_p50_ms", "latency_p95_ms",
                    "latency_p99_ms", "latency_min_ms", "latency_max_ms", "ttft_avg_ms", "ttft_p95_ms",
                    "generation_rate_tok_per_s", "output_tokens", "tpot_avg_ms", "itl_avg_ms",
                    "total_tok_per_s", "kv_cache_hit_pct"}
        self.assertEqual(set(PANEL_FIELDS), required)
        self.assertEqual(len(set(PANEL_FIELDS)), 19)
        self.assertEqual(STOP_POLICIES, ("observe_and_continue", "stop_after_next_slo_breach"))

    def test_tampered_plan_or_state_and_unowned_observation_are_refused(self):
        plan = self.plan()
        for update in ({"minimum_samples": {"agent_terminal_tasks": 1}},
                       {"execution": dict(plan["execution"], max_reverify_per_tier=2)},
                       {"runtime": dict(plan["runtime"], reverify={"concurrency": 128})}):
            modified = copy.deepcopy(plan)
            modified.update(update)
            modified["plan_sha256"] = plan_hash({key: value for key, value in modified.items() if key != "plan_sha256"})
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_plan(modified)
        state = load_state(plan, plan["state_file"])
        state["plan_sha256"] = "0" * 64
        atomic_json(plan["state_file"], state)
        with self.assertRaisesRegex(ValueError, "state identity"):
            load_state(plan, plan["state_file"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            evaluate(plan, [self.meta(128), self.meta(128)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
