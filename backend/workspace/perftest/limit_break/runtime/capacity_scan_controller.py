#!/usr/bin/env python3
"""Relay one closed tier at a time; explicitly authorize a single isolated reverify.

No model traffic is generated here. Exit 42 means a terminal/no-new-load policy
stop; exit 43 means evidence is held and needs diagnosis (not automatic retry).
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import capacity_scan_policy as policy


def args_parser():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("next", "record", "authorize-reverify"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--plan", type=Path, required=True)
        cmd.add_argument("--state", type=Path, required=True)
        if action == "record":
            cmd.add_argument("--conc", type=int, required=True)
            cmd.add_argument("--attempt", type=int, choices=(0, 1), default=0)
    return parser


def checked_paths(plan: dict, state_path: Path) -> tuple[Path, Path]:
    root = Path(plan["outputs_dir"]).resolve()
    state_path = state_path.resolve()
    if state_path.parent != root:
        raise RuntimeError("state must be at the exact top of this plan's isolated result root")
    return root, state_path


def result_name(plan: dict, conc: int) -> str:
    return f"agent_c{conc}.json" if plan["runner"] == "agent" else f"c{conc}.json"


def source_result(plan: dict, conc: int, attempt: int = 0) -> Path:
    if attempt == 1:
        target = policy.reverify_result_path(plan, conc, result_name(plan, conc))
        recovered = target.with_name("__token_v2_" + target.name)
        return recovered if recovered.is_file() else target
    tier = Path(plan["outputs_dir"]) / plan["sid"]
    name = result_name(plan, conc)
    canonical = tier / name
    for version in ("v2", "v1"):
        recovered = tier / (f"__token_{version}_" + name)
        if recovered.is_file():
            return recovered
    return canonical


def load(plan_path: Path, state_path: Path) -> tuple[dict, dict, Path]:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    root, state_path = checked_paths(plan, state_path)
    state = policy.load_state(plan, state_path)
    return plan, state, state_path


def capture(plan: dict, state_path: Path, conc: int, attempt: int = 0, *,
            measurement_plan: dict | None = None, authorization_plan: dict | None = None,
            evidence_collector=None) -> dict:
    """Capture an issued result, with an explicit storage-only replay binding.

    The normal execution path supplies none of the optional arguments. A replay
    must separately prove that measurement_plan only relocates the root and
    authorization_plan is the immutable issued workload identity.
    """
    _, state_path = checked_paths(plan, state_path)
    state = policy.load_state(plan, state_path)
    measurement_plan = measurement_plan or plan
    authorization_plan = authorization_plan or plan
    source = source_result(measurement_plan, conc, attempt)
    if not source.is_file():
        raise FileNotFoundError(f"no validated result for c{conc} attempt={attempt}")
    if (conc, attempt) != (state["pending_conc"], state["pending_attempt"]):
        raise RuntimeError("result was not issued by the current exact state transition")
    result = json.loads(source.read_text(encoding="utf-8"))
    if int(result.get("reverify_attempt") or 0) != attempt:
        raise RuntimeError("result attempt must exactly match the issued original/reverify execution")
    auth_path = None
    if attempt == 1:
        auth_path = reverify_root(plan, conc) / "authorization.json"
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        original = next(row for row in state["observations"]
                        if row["concurrency"] == conc and row.get("attempt", 0) == 0)
        if (auth.get("plan_sha256") != policy.plan_sha256(authorization_plan)
                or auth.get("workload_plan_sha256") != policy.workload_sha256(authorization_plan)
                or auth.get("concurrency") != conc or auth.get("attempt") != 1
                or auth.get("original_result_sha256") != original["result_sha256"]
                or auth.get("isolated_reverify") is not True):
            raise RuntimeError("reverify is not bound to this exact plan and original result")
    row = policy.measure(measurement_plan, result, source)
    if evidence_collector is None:
        from capacity_scan_evidence import collect as evidence_collector
    row["service_evidence"] = evidence_collector(measurement_plan, result, source)
    if attempt == 1:
        row["reverification_of_sha256"] = original["result_sha256"]
        row["isolated_reverify"] = True
    decision = policy.apply_result(plan, state, row, attempt=attempt)
    # The same audit path cannot be claimed until all measurement/evidence gates pass.
    policy.atomic_save(state, state_path)
    return decision


# A controller-code handoff recalculates its captured rows before reopening the
# queue. It is scoped by the batch-specific handoff, not a generic persistent
# flag whose early-exit replay could bypass a later agent's established contract.


def reverify_root(plan: dict, conc: int) -> Path:
    return Path(plan["outputs_dir"]).resolve() / f"reverification_c{conc}"


def authorize_reverify(plan_path: Path, state_path: Path) -> dict:
    plan, state, state_path = load(plan_path, state_path)
    if plan.get("reverify_attempt"):
        raise RuntimeError("a reverify execution plan cannot authorize another reverify")
    decision = policy.authorize_reverify(plan, state)
    conc = decision["conc"]
    target = reverify_root(plan, conc)
    original = next(row for row in state["observations"]
                    if row["concurrency"] == conc and row.get("attempt", 0) == 0)
    execution_plan = dict(plan, outputs_dir=str(target),
                          sid=plan["sid"], reverify_attempt=1)
    auth = {"schema": "isolated-reverify-v1", "sid": plan["sid"],
            "concurrency": conc, "attempt": 1, "isolated_reverify": True,
            "plan_sha256": policy.plan_sha256(plan),
            "workload_plan_sha256": policy.workload_sha256(plan),
            "original_result_sha256": original["result_sha256"],
            "original_error_classes": original.get("error_flags") or []}
    paths = (target / "execution_plan.json", target / "authorization.json")
    if target.exists():
        # A worker may have closed while admission was interrupted. Re-read
        # this exact authorization; never create another root or consumption.
        if (not target.is_dir() or any(path.is_symlink() or not path.is_file() for path in paths)
                or json.loads(paths[0].read_text(encoding="utf-8")) != execution_plan
                or json.loads(paths[1].read_text(encoding="utf-8")) != auth):
            raise RuntimeError("existing reverify authorization differs from this exact held original")
        if source_result(plan, conc, attempt=1).is_file():
            print("EXISTING_REVERIFY_AUTHORIZATION_RETAINED_FOR_OFFLINE_CAPTURE", flush=True)
        else:
            print("EXISTING_REVERIFY_AUTHORIZATION_RETAINED_NO_NEW_ISSUANCE", flush=True)
    else:
        target.mkdir(parents=True, exist_ok=False)
        for path, value in zip(paths, (execution_plan, auth)):
            pending = path.with_suffix(".pending")
            pending.write_text(json.dumps(value, ensure_ascii=False, indent=1)
                               + "\n", encoding="utf-8")
            pending.replace(path)
    return dict(decision, execution_plan=str(target / "execution_plan.json"),
                isolated_root=str(target))


def main() -> int:
    args = args_parser().parse_args()
    if args.action == "authorize-reverify":
        print(json.dumps(authorize_reverify(args.plan, args.state), ensure_ascii=False), flush=True)
        return 0
    plan, state, state_path = load(args.plan, args.state)
    if args.action == "record":
        decision = capture(plan, state_path, args.conc, args.attempt)
        print(json.dumps(decision, ensure_ascii=False), flush=True)
        return 0
    if not state_path.exists():
        policy.atomic_save(state, state_path)
    decision = policy.evaluate(plan, state["observations"])
    print(json.dumps(decision, ensure_ascii=False), flush=True)
    if decision["action"] in {"continue"}:
        return 0
    if decision["action"] in {"hold_diagnose", "observation_low_confidence"}:
        return 43
    return 42


if __name__ == "__main__":
    raise SystemExit(main())
