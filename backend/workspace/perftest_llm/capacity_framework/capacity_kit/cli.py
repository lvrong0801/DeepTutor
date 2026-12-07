"""prepare/validate/run/status/report are the only normal operator actions."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .contracts import atomic_json, build_plan, load_plan
from .queue import request_stop, run_queue, status
from .contracts import load_state
from .report import generate_reports
from .recovery import authorize_reverify


def main(argv=None):
    parser = argparse.ArgumentParser(prog="capacity")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "validate"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--config", type=Path, required=True)
        cmd.add_argument("--output-root", type=Path, required=True)
    for name in ("run", "status", "report", "stop"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--plan", type=Path, required=True)
    cmd = sub.add_parser("authorize-reverify")
    cmd.add_argument("--plan", type=Path, required=True)
    cmd.add_argument("--concurrency", type=int, required=True)
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if config.get("execution", {}).get("operator_confirmation") != "I_UNDERSTAND_THIS_CAN_ISSUE_MODEL_REQUESTS":
            raise ValueError("explicit operator confirmation must be reviewed in the input config")
        plan = build_plan(config, args.output_root)
        target = Path(plan["results_root"]) / "plan.json"
        atomic_json(target, plan, new=True)
        result = {"plan": str(target), "plan_sha256": plan["plan_sha256"]}
    elif args.command == "validate":
        config = json.loads(args.config.read_text(encoding="utf-8"))
        plan = build_plan(config, args.output_root)
        from .contracts import validate_plan
        validate_plan(plan)
        result = {"valid": True, "tiers": plan["scan"]["tiers"], "plan_sha256": plan["plan_sha256"],
                  "mode": plan["runtime"]["mode"], "no_requests_issued": True}
    elif args.command == "run":
        result = run_queue(args.plan)
    elif args.command == "status":
        result = status(args.plan)
    elif args.command == "stop":
        result = request_stop(args.plan)
    elif args.command == "report":
        plan = load_plan(args.plan)
        state = load_state(plan, plan["state_file"])
        generated = generate_reports(plan, state)
        result = {key: str(value) for key, value in generated.items()}
    else:
        result = authorize_reverify(args.plan, args.concurrency, args.reviewer, args.reason)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
