"""Offline lifecycle and concurrency tests; all model calls are local fakes."""
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_framework import fast_simulate_reply, sample_config
from capacity_kit.contracts import atomic_json, build_plan, load_state
from capacity_kit.evidence import Audit, aggregate, metadata, read_only
from capacity_kit.queue import exclusive_lock, request_stop, run_queue
from capacity_kit.runners import (
    EvidenceHoldRequired, TransportError, UserStopRequested,
    agent_first_prompt, dataset_prompt, run_task, run_tier,
)
from fixtures import complete_evidence_window


def fast_simulate_reply(messages, plan=None, **kwargs):
    from test_framework import fast_simulate_reply as reply
    if plan is None:
        raise ValueError("fake streaming client requires its exact plan")
    return reply(messages, plan=plan, **kwargs)


class LifecycleRegression(unittest.TestCase):
    def setUp(self):
        self.temp = __import__("tempfile").TemporaryDirectory()
        self.root = Path(self.temp.name) / "TEST_SCENARIO" / "case"

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, form="agent"):
        return build_plan(sample_config(form), self.root)

    def test_owner_mid_tier_stop_seals_partial_and_returns_receipt(self):
        plan = self.plan()
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        def stops_after_raw_fixture(plan, audit, conc, issued, factory):
            complete_evidence_window(plan, audit, conc, issued, factory)
            request_stop(plan_path, "offline explicit mid-tier stop")
            raise UserStopRequested("request acknowledged; worker cleanup follows")
        result = run_queue(plan_path, _test_runner=stops_after_raw_fixture)
        self.assertEqual(result["phase"], "user_stopped")
        state = load_state(plan, plan["state_file"])
        self.assertEqual(state["observations"], [])
        self.assertEqual(state["pid"], None)
        self.assertIsNone(state["pending_concurrency"])
        audit = Path(plan["results_root"]) / "tiers/c128/attempt_0/c128_a0.sqlite"
        connection = read_only(audit)
        try:
            self.assertGreater(connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
            self.assertFalse(metadata(connection)["window_terminal"]["complete"])
        finally:
            connection.close()
        with self.assertRaisesRegex(ValueError, "partial window"):
            aggregate(audit, plan, 128, 0)
        receipt = json.loads((Path(plan["results_root"]) / "stop_receipt.json").read_text(encoding="utf-8"))
        self.assertTrue(receipt["queue_exiting"])
        self.assertFalse([thread for thread in threading.enumerate()
                          if thread.name == "capacity-readonly-heartbeat" and thread.is_alive()])
        self.assertEqual(run_queue(plan_path)["status"], "idempotent_terminal")

    def test_real_threaded_tier_commits_dataset_and_agent_requests(self):
        from capacity_kit import runners
        for form in ("dataset", "agent"):
            with self.subTest(form=form):
                plan = self.plan(form)
                counter = {"calls": 0, "tasks": 0}
                lock = threading.Lock()
                class Client:
                    def __init__(self):
                        self.plan = plan
                    def stream(self, messages, max_tokens):
                        with lock:
                            counter["calls"] += 1
                        return fast_simulate_reply(messages, plan=self.plan)
                original = runners.run_task
                def task_boundary(*args, **kwargs):
                    task = original(*args, **kwargs)
                    with lock:
                        counter["tasks"] += 1
                    return task
                def stop_check():
                    with lock:
                        return counter["tasks"] >= 4
                identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                            "run_id": plan["run_id"], "form": form, "model_id": plan["model_id"],
                            "concurrency": 4, "attempt": 0, "issued_at": time.time() - 1.1}
                audit_path = Path(plan["results_root"]) / f"audit-{form}.sqlite"
                audit = Audit(audit_path, identity)
                try:
                    with mock.patch.object(runners, "run_task", side_effect=task_boundary):
                        with self.assertRaises(UserStopRequested):
                            run_tier(plan, audit, 4, identity["issued_at"], Client,
                                     disable_timing=True, stop_check=stop_check)
                    audit.close({"complete": False})
                finally:
                    audit.close({"complete": False})
                connection = read_only(audit_path)
                try:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 4)
                    expected_calls = 4 if form == "dataset" else 20
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0], expected_calls)
                    self.assertGreater(counter["calls"], 0)
                finally:
                    connection.close()
                self.assertEqual(audit.attempt, 0)
                self.assertEqual(len(list(Path(plan["results_root"]).glob("*.sqlite-wal"))), 0)

    def test_real_executor_accepts_a_bounded_explicit_user_stop(self):
        plan = self.plan("dataset")
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        lock = threading.Lock()
        issued_at_stop = {"count": None}
        calls = {"count": 0}
        tasks = {"rows": ()}
        class Client:
            def __init__(self):
                self.plan = plan
            def stream(self, messages, max_tokens):
                with lock:
                    calls["count"] += 1
                    if calls["count"] == 3:
                        request_stop(plan_path, "explicit stop during real worker lifecycle")
                        issued_at_stop["count"] = calls["count"]
                return fast_simulate_reply(messages, plan=self.plan)
        def runner(p, audit, concurrency, wall_start, _):
            try:
                tasks["rows"] = tuple(run_tier(
                    p, audit, concurrency, wall_start, Client, disable_timing=True)["tasks"])
                self.fail("explicit stop must not become a completed tier")
            except UserStopRequested as exc:
                tasks["rows"] = exc.tasks
                raise
        outcome = run_queue(plan_path, _test_runner=runner)
        self.assertEqual(outcome["phase"], "user_stopped")
        state = load_state(plan, plan["state_file"])
        self.assertEqual(state["observations"], [])
        self.assertIsNone(state["pid"])
        self.assertEqual(issued_at_stop["count"], 3)
        self.assertTrue(tasks["rows"])
        self.assertTrue(all(0 <= task["completed_turns"] <= 1 for task in tasks["rows"]))
        connection = read_only(Path(plan["results_root"]) / "tiers/c128/attempt_0/c128_a0.sqlite")
        try:
            terminal = metadata(connection)["window_terminal"]
            count = connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, calls["count"])
        self.assertFalse(terminal["complete"])
        self.assertTrue((Path(plan["results_root"]) / "stop_receipt.json").is_file())
        self.assertEqual(run_queue(plan_path)["new_model_requests"], 0)

    def test_real_agent_worker_stops_before_the_next_model_turn(self):
        plan = self.plan("agent")
        identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                    "concurrency": 1, "attempt": 0, "issued_at": time.time()}
        audit = Audit(Path(plan["results_root"]) / "agent-partial.sqlite", identity)
        calls = {"count": 0}
        class Client:
            def __init__(self):
                self.plan = plan
            def stream(self, messages, max_tokens):
                calls["count"] += 1
                return fast_simulate_reply(messages, plan=self.plan)
        try:
            observed = run_task(plan, 0, 0, identity["issued_at"], Client(), audit,
                                stop_check=lambda: calls["count"] >= 1)
        finally:
            audit.close({"complete": False})
        self.assertEqual(calls["count"], 1)
        self.assertEqual(observed["completed_turns"], 1)
        self.assertTrue(observed["user_stopped"])
        self.assertFalse(observed["technically_complete"])
        self.assertFalse(observed["chain_complete"])
        self.assertEqual(len(observed["chain_snapshots"]), 1)

    def test_qualification_gaps_hold_queue_and_permit_an_explicit_final_stop(self):
        for form in ("dataset", "agent"):
            with self.subTest(form=form):
                config = sample_config(form, run_id=form)
                plan = build_plan(config, self.root.parent / form)
                plan_path = Path(plan["results_root"]) / "plan.json"
                atomic_json(plan_path, plan, new=True)
                def insufficient(p, audit, concurrency, issued_at, factory):
                    class Client:
                        def __init__(self):
                            self.plan = p
                        def stream(self, messages, max_tokens):
                            return fast_simulate_reply(messages, plan=self.plan)
                    run_tier(p, audit, 1, issued_at, Client, disable_timing=True)
                with self.assertRaisesRegex(RuntimeError, "hold_evidence"):
                    run_queue(plan_path, _test_runner=insufficient)
                state = load_state(plan, plan["state_file"])
                self.assertEqual(len(state["observations"]), 1)
                self.assertFalse(state["observations"][0]["slo_evaluable"])
                expected_gap = "dataset_min_samples" if form == "dataset" else "agent_min_terminal_tasks"
                self.assertIn(expected_gap, state["observations"][0]["qualification_gaps"])
                self.assertEqual(state["observations"][0]["slo_violations"], [])
                self.assertEqual(state["phase"], "evidence_held", state.get("decision"))
                with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
                    run_queue(plan_path, _test_runner=lambda *args: self.fail("no next tier"))
                request_stop(plan_path, "explicitly preserve the evidence-held queue")
                outcome = run_queue(plan_path, _test_runner=lambda *args: self.fail("no next tier"))
                self.assertEqual(outcome["phase"], "user_stopped")
                self.assertEqual(len(load_state(plan, plan["state_file"])["observations"]), 1)
                self.assertTrue((Path(plan["results_root"]) / "stop_receipt.json").is_file())

    def test_production_error_holds_partial_evidence_without_any_socket(self):
        config = sample_config("dataset")
        config["runtime"] = {"mode": "openai_http", "source": {"expected_hostname": "offline-host"},
                             "allowed_imports": {"socket": "socket", "urllib.request": "urllib.request"}}
        plan = build_plan(config, self.root)
        path = Path(plan["results_root"]) / "plan.json"
        atomic_json(path, plan, new=True)
        calibration = {"schema": "load-calibration/v1", "plan_sha256": plan["plan_sha256"],
                       "model_id": plan["model_id"], "source": plan["runtime"]["source"],
                       "status": "verified", "requests": [
                           {"model_id": plan["model_id"], "terminal_observed": True,
                            "input_tokens": 8192, "output_tokens": 1024,
                            "request_sha256": "1" * 64, "raw_response_sha256": "2" * 64,
                            "evidence_file": "offline-fixture.json"}]}
        atomic_json(Path(plan["results_root"]) / "calibration.json", calibration, new=True)
        # Identity/syntax-only calibration fixture. No request was issued and
        # this fixture cannot label an offline diagnostic as model measurement.
        # No request was issued for this gate-only fixture.
        atomic_json(Path(plan["results_root"]) / "calibration_evidence" / "offline-fixture.json",
                    {"schema": "offline-calibration-fixture/v1", "measured": False}, new=True)
        class Client:
            def __init__(self):
                self.plan = plan
            def stream(self, messages, max_tokens):
                from capacity_kit.runners import TransportError, request_body_digest
                raise TransportError("offline classified failure", "http_error", http_status=503,
                                     raw_usage={"prompt_tokens": 1}, wall_start=123.0, wall_end=124.0,
                                     request_sha256=request_body_digest(plan, messages, max_tokens))
        def issued(p, audit, concurrency, wall_start, factory):
            run_tier(p, audit, 1, wall_start, Client, disable_timing=True)
        with mock.patch("urllib.request.urlopen") as network:
            with self.assertRaisesRegex(RuntimeError, "diagnostic hold"):
                run_queue(path, _test_runner=issued)
        network.assert_not_called()
        self.assertEqual(load_state(plan, plan["state_file"])["phase"], "evidence_held")
        audit_path = Path(plan["results_root"]) / "tiers/c128/attempt_0/c128_a0.sqlite"
        from capacity_kit.evidence import read_only
        connection = read_only(audit_path)
        try:
            row = dict(zip([col[1] for col in connection.execute("PRAGMA table_info(requests)")],
                          connection.execute("SELECT * FROM requests").fetchone()))
            self.assertFalse(metadata(connection)["window_terminal"]["complete"])
        finally:
            connection.close()
        self.assertEqual((row["started"], row["ended"]), (123.0, 124.0))
        self.assertEqual(row["technical_success"], 0)
        self.assertEqual(row["terminal_observed"], 0)
        self.assertEqual(row["error_class"], "http_error")
        diagnostics = list(audit_path.parent.glob("request_diagnostics/*.json"))
        self.assertEqual(len(diagnostics), 1)
        from capacity_kit.contracts import sha_file
        self.assertEqual(sha_file(diagnostics[0]), row["diagnostic_sha256"])
        self.assertEqual(diagnostics[0].stat().st_size, row["diagnostic_bytes"])
        payload = diagnostics[0].read_text(encoding="utf-8")
        self.assertNotIn("Authorization", payload)
        self.assertNotIn("messages", payload)
        with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
            run_queue(path, _test_runner=lambda *args: self.fail("diagnosed partial tier cannot resume"))

    def test_agent_transport_failure_stops_before_another_model_turn_and_diagnostic_is_bound(self):
        plan = self.plan("agent")
        identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                    "concurrency": 1, "attempt": 0, "issued_at": time.time()}
        audit_path = Path(plan["results_root"]) / "agent-transport-failure.sqlite"
        audit = Audit(audit_path, identity)
        calls = {"count": 0}

        class Client:
            def __init__(self):
                self.plan = plan
            def stream(self, messages, max_tokens):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise TransportError("offline transport failure", "service_fault", http_status=503,
                                         raw_usage={"prompt_tokens": 2, "messages": [{"content": "secret"}]},
                                         request_sha256="f" * 64)
                return fast_simulate_reply(messages, plan=plan)

        with mock.patch("urllib.request.urlopen") as network:
            with self.assertRaisesRegex(EvidenceHoldRequired, "diagnostic hold"):
                run_tier(plan, audit, 1, identity["issued_at"], Client, disable_timing=True)
            audit.close({"complete": False})
        network.assert_not_called()
        self.assertEqual(calls["count"], 2)
        connection = read_only(audit_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            self.assertFalse(metadata(connection)["window_terminal"]["complete"])
        finally:
            connection.close()
        diagnostics = list(audit_path.parent.glob("request_diagnostics/*.json"))
        self.assertEqual(len(diagnostics), 1)
        payload = json.loads(diagnostics[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["raw_usage"]["messages"], "<redacted>")
        self.assertNotIn("secret", diagnostics[0].read_text(encoding="utf-8"))

    def test_explicit_none_failure_times_have_finite_request_local_fallbacks(self):
        plan = self.plan("dataset")
        identity = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                    "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                    "concurrency": 1, "attempt": 0, "issued_at": time.time()}
        audit_path = Path(plan["results_root"]) / "failure-time-fallback.sqlite"
        audit = Audit(audit_path, identity)

        class Client:
            def stream(self, messages, max_tokens):
                raise TransportError("offline missing time metadata", "service_fault",
                                     wall_start=None, wall_end=None)

        with mock.patch("urllib.request.urlopen") as network:
            with self.assertRaisesRegex(EvidenceHoldRequired, "diagnostic hold"):
                run_tier(plan, audit, 1, identity["issued_at"], Client, disable_timing=True)
            audit.close({"complete": False})
        network.assert_not_called()
        connection = read_only(audit_path)
        try:
            started, ended = connection.execute("SELECT started,ended FROM requests").fetchone()
        finally:
            connection.close()
        self.assertGreater(started, identity["issued_at"])
        self.assertGreaterEqual(ended, started)
        diagnostic = json.loads(next(audit_path.parent.glob("request_diagnostics/*.json")).read_text(encoding="utf-8"))
        self.assertEqual((diagnostic["wall_start"], diagnostic["wall_end"]), (started, ended))

    def test_foreign_stop_marker_never_stops_this_plan(self):
        for path_type in ("request_stop.json", "stop-policy.json"):
            with self.subTest(path_type=path_type):
                config = sample_config("dataset", run_id=path_type.replace(".", "-"))
                plan = build_plan(config, self.root.parent / config["run_id"])
                plan_path = Path(plan["results_root"]) / "plan.json"
                atomic_json(plan_path, plan, new=True)
                atomic_json(Path(plan["results_root"]) / path_type,
                            {"type": "user_requested_stop", "plan_sha256": "0" * 64}, new=True)
                with self.assertRaisesRegex(ValueError, "stop marker identity"):
                    run_queue(plan_path, _test_runner=lambda *args: self.fail("no load"))
                self.assertEqual(load_state(plan, plan["state_file"])["phase"], "execution_failed")
                self.assertFalse((Path(plan["results_root"]) / "tiers").exists())

    def test_exact_os_lock_and_writable_namespace_isolation(self):
        plan = self.plan()
        with exclusive_lock(plan["queue_lock"]):
            with self.assertRaisesRegex(RuntimeError, "another queue owns"):
                with exclusive_lock(plan["queue_lock"]):
                    pass
        second = build_plan(sample_config(run_id="second"), self.root.parent / "second")
        with exclusive_lock(plan["queue_lock"]), exclusive_lock(second["queue_lock"]):
            pass
        self.assertNotEqual(plan["results_root"], second["results_root"])
        self.assertNotEqual(dataset_prompt(plan, "same"), dataset_prompt(second, "same"))
        other_scenario = build_plan(sample_config(run_id="other", scenario_id="SECOND_SCENARIO"), Path(self.temp.name) / "SECOND_SCENARIO" / "other")
        self.assertNotEqual(agent_first_prompt(plan, "same"), agent_first_prompt(other_scenario, "same"))
        self.assertNotEqual(agent_first_prompt(plan, "same"), agent_first_prompt(second, "same"))

    def test_unowned_stop_signal_is_an_execution_not_user_termination(self):
        plan = self.plan()
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        with self.assertRaisesRegex(RuntimeError, "explicit stop marker"):
            run_queue(plan_path, _test_runner=lambda *args: (_ for _ in ()).throw(
                UserStopRequested("unowned signal")))
        self.assertEqual(load_state(plan, plan["state_file"])["phase"], "execution_failed")
        self.assertFalse((Path(plan["results_root"]) / "stop_receipt.json").exists())

    def test_stop_before_first_issuance_keeps_zero_new_requests(self):
        plan = self.plan()
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        request_stop(plan_path, "explicit boundary stop")
        result = run_queue(plan_path, _test_runner=lambda *args: self.fail("must not issue load"))
        self.assertEqual(result["phase"], "user_stopped")
        self.assertEqual(load_state(plan, plan["state_file"])["observations"], [])
        self.assertTrue((Path(plan["results_root"]) / "stop_receipt.json").is_file())
        self.assertEqual(run_queue(plan_path)["new_model_requests"], 0)

    def test_authorization_before_audit_leaves_an_explicit_diagnostic_stop(self):
        plan = self.plan()
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        with mock.patch("capacity_kit.queue.Audit", side_effect=PermissionError("pre-issuance denied")):
            with self.assertRaises(PermissionError):
                run_queue(plan_path, _test_runner=lambda *args: self.fail("no request may be issued"))
        state = load_state(plan, plan["state_file"])
        self.assertEqual(state["phase"], "execution_failed")
        self.assertEqual(state["observations"], [])

    def test_dataset_complete_fourteen_tier_boundary_and_idempotent_reentry(self):
        plan = self.plan("dataset")
        plan_path = Path(plan["results_root"]) / "plan.json"
        atomic_json(plan_path, plan, new=True)
        result = run_queue(plan_path, _test_runner=complete_evidence_window)
        self.assertEqual(result["phase"], "completed_boundary")
        state = load_state(plan, plan["state_file"])
        self.assertEqual([row["concurrency"] for row in state["observations"]], plan["scan"]["tiers"])
        self.assertEqual(len(state["observations"]), 14)
        self.assertTrue(all(not row["qualification_gaps"] for row in state["observations"]))
        self.assertEqual(run_queue(plan_path)["new_model_requests"], 0)
        self.assertIn("OFFLINE_SIMULATION_NOT_MEASURED",
                      (Path(plan["results_root"]) / "report.html").read_text(encoding="utf-8"))

    def test_form_specific_evidence_and_prompt_identity(self):
        for form in ("dataset", "agent"):
            plan = self.plan(form)
            self.assertEqual(plan["workload"]["tool_execution"],
                             "none" if form == "dataset" else "simulated_context_only")
            self.assertIn(form, plan["slo"]["profile_id"])
        first = self.plan("dataset")
        self.assertNotEqual(first["scenario_id"] + first["run_id"], "")
        self.assertNotEqual(dataset_prompt(self.plan("dataset"), "same"), agent_first_prompt(self.plan("agent"), "same"))
