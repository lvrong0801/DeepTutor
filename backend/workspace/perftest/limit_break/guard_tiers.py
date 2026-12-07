# -*- coding: utf-8 -*-
"""LIMIT_BREAK plan 守卫 — 2026-11-17 报告口径

校验:
- 配置 cap 是负载派发/诊断信息，不能作为模型墙或禁止固定种子观察的理由。
- 三模型统一种子档，之后由闭合证据 +32。
- 数据集 plan 必须固定服务端实测 8K/1K，并绑定互异输入资产；Agent plan 必须固定会话模板。
- slo_profile 必须存在于 slo_profiles.py，且 form 与 runner 一致。
- min_success_ratio 必须为 0.0（失败也跑满，不提前截断）。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "runtime"))
from slo_profiles import SLO_PROFILES  # noqa: E402

_id_file = HERE / "model_ids.json"
if not _id_file.is_file():
    _id_file = HERE / "runtime" / "model_ids.json"
MODEL_IDS = json.loads(_id_file.read_text(encoding="utf-8"))

EXPECTED_TOPOLOGY = {
    "DS": {"physical_hosts": 1, "scheduler_nodes": 2, "cards_per_scheduler_node": 4},
    "KIMI": {"physical_hosts": 2, "scheduler_nodes": 2, "cards_per_scheduler_node": 8},
    "KIMI_PRO": {"physical_hosts": 2, "scheduler_nodes": 2, "cards_per_scheduler_node": 8},
}
SEED_TIERS = [8, 16, 32, 64, 128]

CAP_FILE = Path(os.environ.get("LIMIT_CAPS_FILE") or "")
if not CAP_FILE.is_file():
    for c in (HERE / "caps.json", HERE / "runtime" / "caps.json"):
        if c.is_file():
            CAP_FILE = c
            break
if not CAP_FILE.is_file():
    raise SystemExit(f"caps.json not found near {HERE}")
CAPS = json.loads(CAP_FILE.read_text(encoding="utf-8"))


def expected_keys_n(mk: str) -> int:
    return int(CAPS[mk]["keys_n"])


def check_plan(plan: dict, plan_path: Path | None = None) -> list[str]:
    errs = []
    sid = plan.get("sid", "")
    try:
        mk = sid.split("-")[1].upper()
    except Exception:
        return [f"{sid}: cannot parse model key"]
    if mk not in CAPS:
        return [f"{sid}: unknown model {mk}"]
    if plan.get("model") != MODEL_IDS[mk]:
        errs.append(f"{sid}: model ID 大小写或取值不匹配")
    if plan.get("tiers") != SEED_TIERS or plan.get("seed_tiers") != SEED_TIERS:
        errs.append(f"{sid}: 三模型必须使用固定种子档 {SEED_TIERS}，之后只能按闭合证据 +32")
    topo = plan.get("topology") or {}
    for key, expected in EXPECTED_TOPOLOGY[mk].items():
        if topo.get(key) != expected:
            errs.append(f"{sid}: topology.{key} != {expected}")
    if topo.get("total_cards") != topo.get("scheduler_nodes", 0) * topo.get("cards_per_scheduler_node", 0):
        errs.append(f"{sid}: topology.total_cards 错误")

    per_key, total = CAPS[mk]["per_key"], CAPS[mk]["total"]
    keys = plan.get("api_keys") or []
    want_keys = expected_keys_n(mk)
    if len(keys) != want_keys:
        errs.append(f"{sid}: keys {len(keys)} != {want_keys}")
    cap = (int(total) if int(per_key) == 0
           else min(int(total), int(per_key) * max(1, len(keys))))
    if plan.get("per_key_limit") != int(per_key):
        errs.append(f"{sid}: per_key_limit {plan.get('per_key_limit')} != {per_key}")
    nominal_per_key = int(CAPS[mk].get("nominal_per_key") or 0)
    if plan.get("nominal_per_key") != nominal_per_key:
        errs.append(f"{sid}: nominal_per_key must equal configured primary-key limit evidence")
    capacity_scan = plan.get("exploration_mode") == "capacity_scan"
    if capacity_scan:
        for field in ("hard_cap", "advisory_cap", "total_cap"):
            if plan.get(field) is not None:
                errs.append(f"{sid}: {field} must be null in incremental exploration")
    elif plan.get("total_cap") != int(total):
        errs.append(f"{sid}: total_cap {plan.get('total_cap')} != {total}")
    if plan.get("keys_n") != len(keys):
        errs.append(f"{sid}: keys_n {plan.get('keys_n')} != {len(keys)}")
    fallback = plan.get("fallback") or {}
    all_keys = plan.get("api_keys_all") or []
    if fallback.get("enabled"):
        if len(all_keys) < 2:
            errs.append(f"{sid}: fallback enabled but api_keys_all < 2")
        if int(fallback.get("max_keys") or 0) > len(all_keys):
            errs.append(f"{sid}: fallback max_keys > api_keys_all")
    for field in ("hard_cap", "advisory_cap"):
        v = plan.get(field)
        if v is not None and int(v) > cap:
            errs.append(f"{sid}: {field} {v} > cap {cap}")

    tiers = list(plan.get("tiers") or [])
    seeds = list(plan.get("seed_tiers") or [])
    if not tiers:
        errs.append(f"{sid}: empty tiers")
    if tiers != sorted(tiers):
        errs.append(f"{sid}: tiers not sorted")
    for t in tiers + seeds:
        if t < 1:
            errs.append(f"{sid}: tier {t} must be positive")
        if not capacity_scan and t > cap:
            errs.append(f"{sid}: legacy tier {t} outside 1..{cap}")

    if plan.get("min_success_ratio") != 0.0:
        errs.append(f"{sid}: min_success_ratio != 0.0")
    outputs = str(plan.get("outputs_dir") or "")
    allowed_temp = os.environ.get("LIMIT_OFFLINE_TEST") == "1"
    if plan.get("initial_concurrency") is not None:
        from capacity_scan_policy import SEED_TIERS as CAPACITY_SEEDS
        start = plan["initial_concurrency"]
        if not isinstance(start, int) or isinstance(start, bool) or start not in CAPACITY_SEEDS:
            errs.append(f"{sid}: initial_concurrency must be an explicit permitted seed tier")
    isolated_model_roots = {
        "KIMI_PRO": (
            "/home/jstoken/perftest/kimi_pro_8k_1k_20261123/results",
            Path("/home/jstoken/perftest/kimi_pro_8k_1k_20261123/results").as_posix(),
            "/home/jstoken/perftest/kimi_pro_agent_resume_20261125/results",
            "/home/jstoken/perftest/kimi_pro_agent_capacity_c32_20261125/results",
            "/home/jstoken/perftest/kimi_pro_agent_capacity_c128_20261127/results",
            "/home/jstoken/perftest/kimi_pro_agent_capacity_c128_rerun_20261127/results",
            "/home/jstoken/perftest/kimi_pro_agent_capacity_c256_448_20261129/results",
        ),
    }
    allowed_isolated = any(outputs == root or outputs.startswith(root + "/")
                           for root in isolated_model_roots.get(mk, ()))
    if not (allowed_isolated
            or outputs.startswith("/root/perftest/all_v2/results_")
            or outputs.startswith("/tmp/results_")
            or allowed_temp and any(part.startswith("results_") for part in Path(outputs).parts)):
        errs.append(f"{sid}: outputs_dir must be an isolated results_* root")
    if plan.get("reverify_attempt"):
        from capacity_scan_policy import workload_sha256
        root = plan_path.resolve().parent if plan_path else None
        authorization = root / "authorization.json" if root else None
        try:
            auth = json.loads(authorization.read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            auth = {}
        from capacity_scan_policy import plan_sha256
        # The authorization hashes the parent plan, not the child execution
        # root/attempt. Restore exactly those two issuance fields; any load,
        # topology, credential-list, notes or other plan mutation is rejected.
        source = copy.deepcopy(plan)
        source["outputs_dir"] = str(root.parent)
        source.pop("reverify_attempt", None)
        if (plan_path is None or plan_path.name != "execution_plan.json"
                or int(plan["reverify_attempt"]) != 1
                or auth.get("schema") != "isolated-reverify-v1"
                or root.is_symlink() or root.parent.is_symlink()
                or root.name != f"reverification_c{auth.get('concurrency', '')}"
                or outputs != str(root)
                or auth.get("sid") != sid or auth.get("attempt") != 1
                or auth.get("isolated_reverify") is not True
                or auth.get("workload_plan_sha256") != workload_sha256(plan)
                or auth.get("plan_sha256") != plan_sha256(source)):
            errs.append(f"{sid}: reverify must bind its execution_plan, authorization and exact isolated result root")
    elif "/reverification_c" in outputs:
        errs.append(f"{sid}: reverify result root requires explicitly issued isolated execution plan")

    form = plan.get("form")
    runner = plan.get("runner")
    if form not in ("dataset", "agent"):
        errs.append(f"{sid}: form={form!r} not dataset/agent")
    if form == "agent" and runner != "agent":
        errs.append(f"{sid}: form=agent but runner={runner!r}")
    if form == "dataset" and runner != "sweep":
        errs.append(f"{sid}: form=dataset but runner={runner!r}")

    slo_id = plan.get("slo_profile")
    slo = SLO_PROFILES.get(slo_id)
    if not slo:
        errs.append(f"{sid}: unknown slo_profile {slo_id!r}")
    elif form and slo.get("form") != form:
        errs.append(f"{sid}: slo_profile form {slo.get('form')} != plan form {form}")

    if form == "dataset":
        if plan.get("io_profile") != "8K_1K":
            errs.append(f"{sid}: io_profile != 8K_1K")
        if int(plan.get("io_in_tok") or 0) != 8192 or int(plan.get("io_out_tok") or 0) != 1024:
            errs.append(f"{sid}: io_in/out != 8192/1024")
        if plan.get("requests_policy") != "duration":
            errs.append(f"{sid}: requests_policy != duration")
        if int(plan.get("duration") or 0) < int(plan.get("discard_s") or 0) + int(plan.get("measure_s") or 0):
            errs.append(f"{sid}: duration shorter than discard + measure")
    for field, expected in (("duration", 1980), ("discard_s", 180),
                            ("measure_s", 1800), ("min_success_requests", 3000)):
        if int(plan.get(field) or 0) != expected:
            errs.append(f"{sid}: {field} != {expected}")

    for field in ("duration", "discard_s", "measure_s", "min_success_requests"):
        if not int(plan.get(field) or 0):
            errs.append(f"{sid}: {field} missing")
    if form == "dataset":
        if plan.get("prompt_io") != "8K_1K":
            errs.append(f"{sid}: prompt_io != 8K_1K")
        assets = plan.get("prompt_inputs")
        if not all(calibrated for calibrated in (
                (plan.get("io_in_tok_calibration") or {}).get("calibrated"),
                (plan.get("io_out_tok_calibration") or {}).get("calibrated"))):
            errs.append(f"{sid}: both dataset IO dimensions require target-model remote usage calibration")
        if (not isinstance(assets, list) or len(assets) < 4
                or any(item.get("prompt_tokens") != 8192 for item in assets)
                or len({item.get("sha256") for item in assets}) != len(assets)):
            errs.append(f"{sid}: at least four distinct verified 8192-token prompt_inputs are required")
    if form == "agent":
        template = plan.get("session_template") or {}
        if plan.get("turns") != template.get("turns"):
            errs.append(f"{sid}: turns_vs_session_template")
        if not int(plan.get("turns") or 0):
            errs.append(f"{sid}: turns missing")
        if not int(plan.get("system_scale") or 0):
            errs.append(f"{sid}: system_scale missing")
        if not (plan.get("think_time") or []):
            errs.append(f"{sid}: think_time missing")
        if plan.get("session_template") != slo.get("session_template"):
            errs.append(f"{sid}: session_template 与 SLO profile 不同源")
        if slo.get("tool_execution") != "simulated_context_only":
            errs.append(f"{sid}: 未经真实工具证据核验，不得改变 tool_execution 声明")
    if capacity_scan:
        from capacity_scan_policy import validate_plan as validate_capacity_plan
        errs.extend(validate_capacity_plan(plan, execution=bool(plan.get("reverify_attempt"))))
    return errs


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan-file", type=Path)
    args = parser.parse_args()
    errs = []
    if args.plan_file:
        plan = json.loads(args.plan_file.read_text(encoding="utf-8"))
        errs = check_plan(plan, args.plan_file)
        if errs:
            print("FAIL")
            for err in errs:
                print(" -", err)
            return 1
        print(f"OK: isolated execution plan {args.plan_file}")
        return 0
    plans_root = Path(os.environ.get("LIMIT_PLANS_ROOT") or (HERE / "plans"))
    if not plans_root.is_dir():
        plans_root = HERE.parent / "plans"
    plans = []
    for mk in ("DS", "KIMI", "KIMI_PRO"):
        plans.extend(sorted((plans_root / mk).glob(f"S-{mk}-WATER_*-LIMIT.json")))
    if not plans:
        print(f"FAIL: no plans found under {plans_root}")
        return 1
    for fp in plans:
        plan = json.loads(fp.read_text(encoding="utf-8"))
        pe = check_plan(plan)
        if pe:
            errs.extend(f"{fp.name}: {e}" for e in pe)
    if errs:
        print("FAIL")
        for e in errs:
            print(" -", e)
        return 1
    print(f"OK: {len(plans)} plans under {plans_root}, caps from {CAP_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
