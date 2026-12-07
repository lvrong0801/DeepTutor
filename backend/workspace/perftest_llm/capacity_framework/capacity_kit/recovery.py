"""One explicit replacement window, immutable originals and parent acceptance."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .contracts import (atomic_json, compute_plan_identity, load_plan, load_state,
                        sha_file, validate_plan)


def child_paths(plan, concurrency):
    root = Path(plan["results_root"]) / "reverify" / f"c{concurrency}" / plan["scenario_id"] / plan["run_id"]
    return root, root / "plan.json", root / "authorization.json"


def authorize_reverify(plan_path, concurrency, reviewer, reason):
    """Authorization is a bounded command; the queue will later admit this child."""
    from .queue import exclusive_lock
    plan = load_plan(plan_path)
    with exclusive_lock(plan["queue_lock"]):
        state = load_state(plan, plan["state_file"])
        held_for_diagnosis = (state["phase"] == "evidence_held"
                              and (state.get("decision") or {}).get("action") == "hold_diagnose")
        existing = [row for row in state["reverify_authorizations"] if row["concurrency"] == concurrency]
        if existing:
            raise RuntimeError("this tier's only reverify authorization was already issued; never create another")
        if state["phase"] not in {"execution_failed", "reverify_authorized"} and not held_for_diagnosis:
            raise RuntimeError("only a preserved failed/partial diagnostic tier can receive a reverify")
        if concurrency != state["pending_concurrency"] or state["pending_attempt"] != 0:
            raise RuntimeError("reverify must address the exact failed original tier")
        if not reviewer or not reason.strip():
            raise ValueError("explicit reviewer and diagnostic reason are required")
        root = Path(plan["results_root"]) / "tiers" / f"c{concurrency}" / "attempt_0"
        if not root.is_dir():
            raise RuntimeError("original audit directory is missing; refuse to fabricate a recovery point")
        files = [{"name": path.name, "sha256": sha_file(path), "bytes": path.stat().st_size}
                 for path in sorted(root.iterdir())
                 if path.is_file() and path.suffix in {".sqlite", ".json", ".jsonl"}]
        if not files:
            raise RuntimeError("no preserved original audit files")
        directory, execution_plan_path, auth_path = child_paths(plan, concurrency)
        if directory.exists():
            raise RuntimeError("unowned reverify directory; refusing to erase or reuse it")
        identity = dict(plan, results_root=str(directory), state_file=str(directory / "state.json"),
                        queue_lock=str(directory / "queue.lock"))
        identity.pop("plan_sha256", None)
        identity["runtime"] = dict(identity["runtime"], reverify_mode=True, reverify={
            "parent_plan_sha256": plan["plan_sha256"], "concurrency": concurrency,
            "attempt": 1, "max_attempt": 1,
        })
        identity["plan_sha256"] = compute_plan_identity(identity)
        validate_plan(identity)
        auth = {"schema": "single-reverify-authorization/v1", "parent_plan_sha256": plan["plan_sha256"],
                "reverify_plan_sha256": identity["plan_sha256"], "model_id": plan["model_id"],
                "scenario_id": plan["scenario_id"], "run_id": plan["run_id"], "form": plan["form"],
                "concurrency": concurrency, "attempt": 1, "max_attempt": 1,
                "reviewer": reviewer, "reason": reason,
                "original_root": str(root), "original_files": files,
                "consumed": False, "child_complete": False, "parent_admitted": False,
                "child_state_file": str(directory / "state.json"),
                "semantic": "one exact-tier replacement window; original evidence remains immutable"}
        atomic_json(directory / "parent_plan.json", plan, new=True)
        atomic_json(execution_plan_path, identity, new=True)
        atomic_json(auth_path, auth, new=True)
        state["reverify_authorizations"].append(dict(auth))
        state["phase"] = "reverify_authorized"
        state["pending_attempt"] = 0
        state["decision"] = {"action": "reverify_authorized", "concurrency": concurrency,
                             "attempt": 1, "reverify_plan_sha256": identity["plan_sha256"]}
        atomic_json(plan["state_file"], state)
        return auth


def consume_reverify(plan, concurrency):
    """Called while holding both parent and child locks; never manually edited."""
    parent_plan_path = Path(plan["results_root"]) / "parent_plan.json"
    parent = load_plan(parent_plan_path)
    binding = plan["runtime"].get("reverify") or {}
    if binding.get("parent_plan_sha256") != parent["plan_sha256"]:
        raise PermissionError("replacement window's parent identity does not match")
    auth_path = Path(plan["results_root"]) / "authorization.json"
    auth = json.loads(auth_path.read_text(encoding="utf-8"))
    receipt_path = Path(plan["results_root"]) / "authorization_consumed.json"
    expected = {"schema": "single-reverify-authorization/v1", "parent_plan_sha256": parent["plan_sha256"],
                "reverify_plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                "run_id": plan["run_id"], "model_id": plan["model_id"], "form": plan["form"],
                "concurrency": concurrency, "attempt": 1, "max_attempt": 1, "consumed": False,
                "child_complete": False, "parent_admitted": False}
    if any(auth.get(key) != value for key, value in expected.items()):
        raise PermissionError("replacement-window authorization was not exactly valid and unconsumed")
    for row in auth.get("original_files") or []:
        original = Path(auth["original_root"]) / row["name"]
        if not original.is_file() or original.stat().st_size != row["bytes"] or sha_file(original) != row["sha256"]:
            raise PermissionError("original evidence changed; refusing replacement-window dispatch")
    consumption = {"schema": "single-reverify-consumption/v1",
                   "reverify_plan_sha256": plan["plan_sha256"], "concurrency": concurrency,
                   "attempt": 1, "issued_authorization_sha256": sha_file(auth_path),
                   "consumed_by_pid": os.getpid()}
    atomic_json(receipt_path, consumption, new=True)
    return parent, consumption


def accept_reverify(parent, child):
    """Read a child only after its exact terminal state; parent retains both audits."""
    from .evidence import integrity
    child_plan = load_plan(Path(child["results_root"]) / "plan.json")
    child_state = load_state(child_plan, child_plan["state_file"])
    if child_state["phase"] != "user_stopped":
        if child_state["phase"] != "completed_boundary" or len(child_state["observations"]) != 1:
            raise RuntimeError("only one complete replacement-window observation can be admitted")
        binding = child_plan["runtime"]["reverify"]
        conc = binding["concurrency"]
        observation = child_state["observations"][0]
        if (observation["concurrency"] != conc or observation["attempt"] != 1
                or observation["qualification_gaps"] or not observation["complete_window"]):
            raise RuntimeError("a replacement observation is not a qualified complete window")
        audit_path = Path(child_plan["results_root"]) / "tiers" / f"c{conc}" / "attempt_1" / f"c{conc}_a1.sqlite"
        verify = {"audit_sha256": sha_file(audit_path), "audit_bytes": audit_path.stat().st_size,
                  "sqlite_integrity": integrity(audit_path), "audit_file": audit_path.name}
        if verify != observation["evidence"] or verify["sqlite_integrity"] != "ok":
            raise RuntimeError("parent re-read disagrees with replacement evidence")
        auth_path = Path(child_plan["results_root"]) / "authorization.json"
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        for field, expected in (("consumed", False), ("child_complete", False),
                                ("parent_admitted", False), ("reverify_plan_sha256", child_plan["plan_sha256"])):
            if auth.get(field) != expected:
                raise RuntimeError("replacement authorization is not in the exact acceptance state")
        consumption = json.loads((Path(child_plan["results_root"]) / "authorization_consumed.json").read_text(encoding="utf-8"))
        if (consumption.get("reverify_plan_sha256") != child_plan["plan_sha256"]
                or consumption.get("concurrency") != conc or consumption.get("attempt") != 1
                or consumption.get("issued_authorization_sha256") != sha_file(auth_path)):
            raise RuntimeError("replacement consumption receipt is missing or mismatched")
        state = load_state(parent, parent["state_file"])
        if state["phase"] != "reverify_authorized" or state["pending_concurrency"] != conc:
            raise RuntimeError("parent state is not awaiting this exact failed tier")
        if any(row["concurrency"] == conc for row in state["observations"]):
            raise RuntimeError("parent already has an observation for that tier")
        known = [row for row in state["reverify_authorizations"] if row["concurrency"] == conc]
        if len(known) != 1 or known[0]["reverify_plan_sha256"] != child_plan["plan_sha256"]:
            raise RuntimeError("parent did not issue this exact replacement plan")
        receipt = {"schema": "parent-reverify-acceptance/v1", "parent_plan_sha256": parent["plan_sha256"],
                   "child_plan_sha256": child_plan["plan_sha256"], "concurrency": conc, "attempt": 1,
                   "evidence": verify, "original_evidence_retained": True}
        observation = dict(observation, parent_plan_sha256=parent["plan_sha256"],
                           original_audit_retained=True, replacement_window=True,
                           evidence=dict(observation["evidence"], source_root=str(child_plan["results_root"])))
        atomic_json(Path(child_plan["results_root"]) / "parent_acceptance.json", receipt, new=True)
        state["observations"].append(observation)
        state["phase"] = "reverify_completed"
        state["pending_concurrency"] = conc
        state["pending_attempt"] = 1
        state["decision"] = {"action": "reverify_accepted", "concurrency": conc, "attempt": 1,
                             "original_evidence_retained": True}
        atomic_json(parent["state_file"], state)
        return receipt
    raise RuntimeError("a stopped replacement window cannot be silently accepted")
