"""Isolated negative cases for the one authorized replacement window."""
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from capacity_kit.contracts import atomic_json, load_state
from capacity_kit.evidence import integrity, read_only
from capacity_kit.queue import run_queue
from capacity_kit.recovery import authorize_reverify, child_paths, consume_reverify
from capacity_kit.runners import EvidenceHoldRequired, UserStopRequested
from test_framework import sample_config
from fixtures import complete_evidence_window


class RecoveryNegative(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def plan_case(self, run_id):
        plan = __import__("capacity_kit.contracts", fromlist=["build_plan"]).build_plan(
            sample_config(run_id=run_id), self.base / "TEST_SCENARIO" / run_id)
        path = Path(plan["results_root"]) / "plan.json"
        atomic_json(path, plan, new=True)
        def original(plan, audit, concurrency, issued, factory):
            complete_evidence_window(plan, audit, concurrency, issued, factory)
            raise RuntimeError("offline original failure")
        with self.assertRaisesRegex(RuntimeError, "original failure"):
            run_queue(path, _test_runner=original)
        original_db = Path(plan["results_root"]) / "tiers/c128/attempt_0/c128_a0.sqlite"
        return plan, path, original_db

    def test_real_diagnostic_hold_completes_one_exact_parent_child_reverify(self):
        plan = __import__("capacity_kit.contracts", fromlist=["build_plan"]).build_plan(
            sample_config(run_id="real-hold-chain"), self.base / "TEST_SCENARIO" / "real-hold-chain")
        path = Path(plan["results_root"]) / "plan.json"
        atomic_json(path, plan, new=True)

        def original_hold(plan, audit, concurrency, issued, factory):
            complete_evidence_window(plan, audit, concurrency, issued, factory)
            raise EvidenceHoldRequired("offline classified diagnostic; preserve original")

        with self.assertRaisesRegex(EvidenceHoldRequired, "classified diagnostic"):
            run_queue(path, _test_runner=original_hold)
        original_db = Path(plan["results_root"]) / "tiers/c128/attempt_0/c128_a0.sqlite"
        original = original_db.read_bytes()
        original_state = load_state(plan, plan["state_file"])
        self.assertEqual(original_state["phase"], "evidence_held")
        self.assertEqual(original_state["decision"]["action"], "hold_diagnose")
        connection = read_only(original_db)
        try:
            self.assertFalse(json.loads(connection.execute(
                "SELECT value FROM metadata WHERE key='window_terminal'").fetchone()[0])["complete"])
        finally:
            connection.close()
        with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
            run_queue(path, _test_runner=lambda *args: self.fail("held parent cannot issue new load"))

        auth = authorize_reverify(path, 128, "offline-reviewer", "diagnosis complete; approved one replacement")
        _, child_path, _ = child_paths(plan, 128)
        child_result = run_queue(child_path, _test_runner=complete_evidence_window)
        self.assertEqual(child_result["phase"], "completed_boundary")
        self.assertEqual(child_result["observations"], 1)
        self.assertEqual(run_queue(child_path)["new_model_requests"], 0)
        self.assertEqual(original_db.read_bytes(), original)
        self.assertEqual(load_state(plan, plan["state_file"])["observations"], [])

        # This is a structural replacement-window test, not continuation of a
        # real capacity scan. Bound the completion after parent acceptance by
        # patching only its pure policy function; no load, tier or SLO changes
        # are made in the saved parent or child plan.
        with mock.patch("capacity_kit.queue.gated_decision",
                                 return_value={"action": "stop_boundary", "concurrency": 128}):
            parent_result = run_queue(path, _test_runner=lambda *args: self.fail(
                "accepted replacement must not dispatch another parent tier"))
        self.assertEqual(parent_result["phase"], "completed_boundary")
        parent_state = load_state(plan, plan["state_file"])
        self.assertEqual(len(parent_state["observations"]), 1)
        observation = parent_state["observations"][0]
        self.assertEqual((observation["concurrency"], observation["attempt"]), (128, 1))
        self.assertTrue(observation["replacement_window"])
        self.assertEqual(Path(observation["evidence"]["source_root"]), child_path.parent)
        self.assertTrue((child_path.parent / "parent_acceptance.json").is_file())
        self.assertEqual(original_db.read_bytes(), original)
        with self.assertRaisesRegex(RuntimeError, "already issued"):
            authorize_reverify(path, 128, "offline-reviewer", "no second replacement")

    def test_diagnostic_hold_can_authorize_only_its_exact_failed_tier(self):
        plan, path, original_db = self.plan_case("diagnostic-hold")
        state = load_state(plan, plan["state_file"])
        original_pending = state["pending_concurrency"]
        # Model the executor's already-tested EvidenceHoldRequired terminal
        # transition without issuing another request or altering evidence.
        state["phase"] = "evidence_held"
        state["decision"] = {"action": "hold_diagnose", "concurrency": original_pending}
        atomic_json(plan["state_file"], state)
        auth = authorize_reverify(path, original_pending, "offline-reviewer", "classified diagnostic hold")
        self.assertEqual(auth["concurrency"], original_pending)
        self.assertEqual(auth["attempt"], 1)
        with self.assertRaisesRegex(RuntimeError, "already issued"):
            authorize_reverify(path, original_pending, "offline-reviewer", "second attempt")
        _, child_path, _ = child_paths(plan, original_pending)
        child = __import__("capacity_kit.contracts", fromlist=["load_plan"]).load_plan(child_path)
        self.assertEqual(child["runtime"]["reverify"]["concurrency"], original_pending)
        self.assertTrue(original_db.is_file())

    def test_qualification_only_hold_cannot_receive_an_exception_reverify(self):
        plan, path, original_db = self.plan_case("qualification-hold")
        state = load_state(plan, plan["state_file"])
        state["phase"] = "evidence_held"
        state["decision"] = {"action": "hold_evidence", "concurrency": state["pending_concurrency"]}
        atomic_json(plan["state_file"], state)
        with self.assertRaisesRegex(RuntimeError, "diagnostic tier"):
            authorize_reverify(path, 128, "offline-reviewer", "not an executor failure")

    def test_original_db_tampering_blocks_consumption_and_preserves_parent(self):
        plan, path, original_db = self.plan_case("tamper")
        authorize_reverify(path, 128, "offline", "diagnosed synthetic original failure")
        with original_db.open("ab") as handle:
            handle.write(b"offline evidence tamper")
        child_dir, child_path, _ = child_paths(plan, 128)
        with self.assertRaisesRegex(PermissionError, "original evidence changed"):
            consume_reverify(__import__("capacity_kit.contracts", fromlist=["load_plan"]).load_plan(child_path), 128)
        child = __import__("capacity_kit.contracts", fromlist=["load_plan"]).load_plan(child_path)
        with self.assertRaises(PermissionError):
            run_queue(child_path, _test_runner=complete_evidence_window)
        self.assertEqual(load_state(plan, plan["state_file"])["phase"], "reverify_authorized")
        self.assertFalse((child_dir / "authorization_consumed.json").exists())
        self.assertEqual(load_state(plan, plan["state_file"])["observations"], [])
        # sqlite3.Connection context manages transactions, not the file handle.
        connection = read_only(original_db)
        try:
            self.assertGreater(connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
        finally:
            connection.close()

    def test_failed_child_and_stopped_child_are_never_parent_observations(self):
        for mode in ("failed", "stopped"):
            with self.subTest(mode=mode):
                plan, path, original_db = self.plan_case(mode)
                initial_sha = original_db.read_bytes()
                authorize_reverify(path, 128, "offline", mode)
                _, child_path, _ = child_paths(plan, 128)
                def failure(plan, audit, conc, issued, factory):
                    complete_evidence_window(plan, audit, conc, issued, factory)
                    if mode == "failed":
                        raise RuntimeError("offline replacement failure")
                    from capacity_kit.queue import request_stop
                    request_stop(child_path)
                    raise UserStopRequested("offline replacement user stop")
                if mode == "stopped":
                    result = run_queue(child_path, _test_runner=failure)
                    self.assertEqual(result["phase"], "user_stopped")
                if mode == "failed":
                    with self.assertRaisesRegex(RuntimeError, "replacement failure"):
                        run_queue(child_path, _test_runner=failure)
                    child_state = load_state(__import__("capacity_kit.contracts", fromlist=["load_plan"]).load_plan(child_path),
                        child_path.parent / "state.json")
                    self.assertEqual(child_state["phase"], "execution_failed")
                    with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
                        run_queue(child_path, _test_runner=complete_evidence_window)
                else:
                    self.assertEqual(load_state(__import__("capacity_kit.contracts", fromlist=["load_plan"]).load_plan(child_path),
                        child_path.parent / "state.json")["phase"], "user_stopped")
                with self.assertRaisesRegex(RuntimeError, "completed|replacement"):
                    run_queue(path, _test_runner=lambda *args: self.fail("no new parent model load"))
                self.assertEqual(original_db.read_bytes(), initial_sha)
                self.assertEqual(load_state(plan, plan["state_file"])["observations"], [])
                with self.assertRaisesRegex(RuntimeError, "already issued"):
                    authorize_reverify(path, 128, "offline", "second cannot be issued")

    def test_forged_consumption_receipt_is_rejected_by_parent(self):
        plan, path, original_db = self.plan_case("forged")
        authorize_reverify(path, 128, "offline", "diagnosed")
        _, child_path, _ = child_paths(plan, 128)
        real_window = complete_evidence_window
        def checked(plan, audit, conc, issued, factory):
            forged = Path(plan["results_root"]) / "authorization_consumed.json"
            if forged.is_file():
                value = json.loads(forged.read_text(encoding="utf-8"))
                value["attempt"] = 99
                forged.write_text(json.dumps(value), encoding="utf-8")
            return real_window(plan, audit, conc, issued, factory)
        run_queue(child_path, _test_runner=checked)
        with self.assertRaisesRegex(RuntimeError, "consumption|mismatch"):
            run_queue(path, _test_runner=lambda *args: self.fail("must not execute a new parent tier"))
        self.assertEqual(load_state(plan, plan["state_file"])["observations"], [])
        self.assertEqual(integrity(original_db), "ok")
