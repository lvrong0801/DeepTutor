"""把 KIMI_PRO (Kimi-K3.1-Pro) 两个 plan 注册到 DeepTutor testlab perf_scenarios 表的 LIMIT_BREAK 文件夹.

与 _register_to_platform.py 的关系:
- 老脚本默认塞进"模型自己的 folder" (DS/GLM/KIMI 三个 folder uuid 为 2026-11-09 拉的那 3 个);
  本脚本优先按名字 fuzz 找 "LIMIT_BREAK" 文件夹 (兼容 V2 6 个场景的归属),
  兜底走 KIMI folder (7558f6c0...) 然后让前台用户手动拖到 LIMIT_BREAK.
- 幂等, name 已存在即跳过.
- 用的是 config 占位, 真正执行还是 SSH 压测机 nohup bash limit_break_run_kimi_pro.sh.

跑法:
  python _register_kimi_pro_to_platform.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import API_KEYS  # noqa: E402

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
# 平台 LIMIT_BREAK 文件夹 (PS-042~047 所在, 2026-11-12 14:07 从 live API 核实)
LIMIT_BREAK_FOLDER = "0e75a840-3734-4ad0-8458-4e888203f8c1"
# 兜底 (若 LIMIT_BREAK 文件夹查不到) 就放 KIMI folder, 供前台手动拖
FALLBACK_KIMI_FOLDER = "7558f6c0-65a9-4920-b959-7bef452a6af9"

PLATFORM_MODEL_NAME = "kimi-k3.1-pro"      # 平台 model 字段惯例全小写
PRICING_PRO = {"input_per_1m": None, "cached_per_1m": None, "output_per_1m": None}  # 待填


def http_json(method: str, url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-User-Id": "admin"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"{method} {url} → {e.code}: {body}") from e


def _walk_folders(items: list[dict]) -> list[dict]:
    """打平文件夹树 (API 返回的是嵌套结构)."""
    out = []
    def rec(node):
        out.append(node)
        for ch in node.get("children") or []:
            rec(ch)
    for it in items or []:
        rec(it)
    return out


def find_limit_break_folder() -> str | None:
    """在所有 scenario folder 树里按名字 fuzz 找 LIMIT_BREAK (大小写不敏感)."""
    candidates = [
        f"{API}/projects/{PROJECT}/perf-scenario-folders",
        f"{API}/projects/{PROJECT}/scenario-folders",
        f"{API}/projects/{PROJECT}/folders?kind=perf_scenario",
    ]
    for url in candidates:
        try:
            d = http_json("GET", url)
        except Exception:
            continue
        items = d.get("items") or d.get("data") or []
        for f in _walk_folders(items):
            name = (f.get("name") or "").upper()
            if "LIMIT" in name and "BREAK" in name.replace("_", " "):
                return f.get("id") or f.get("uuid")
    return None


def existing_names() -> set[str]:
    d = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios")
    return {s["name"] for s in d.get("items", [])}


def build_scenario_payload(plan: dict, folder_id: str) -> dict:
    sid = plan["sid"]                     # S-KIMI_PRO-WATER_DS-LIMIT
    kind = plan["scenario"]               # WATER_DS / WATER_AGENT
    kind_zh = "数据集" if kind == "WATER_DS" else "Agent"
    tiers = plan["tiers"]
    step = plan.get("step") or 32
    desc_lines = [
        "KIMI_PRO 首测占位场景(SSH 压测机执行栈, 不走平台 Locust runner)",
        f"plan={sid}.json  seed={tiers} 之后每档 +{step} 递进  "
        f"duration={plan['duration']}s×档 (c<=16 窗口缩短 {plan.get('tier_duration_low')}s)  cooldown={plan['cooldown']}s",
        "runner: evalscope TierRunner + adaptive 状态机 (单 key, Kimi-K3.1-Pro)",
        "执行入口: nohup bash /root/perftest/all_v2/bin/limit_break_run_kimi_pro.sh (101.201.72.11)",
        f"结果目录: {plan['outputs_dir']}/{sid}/",
        "停法: 三判据任一连续 2 档触发 → 该 sid stuck; err>80% AND ttft_p99>60s 双触发 ABORT 全部停",
        "rail: 严禁本地直压生产 39.107.51.102:50002",
    ]
    cfg = {
        "model": PLATFORM_MODEL_NAME,
        "api_key": API_KEYS["K1"],
        "base_url": "http://39.107.51.102:50002/v1",
        "pricing": PRICING_PRO,
        "concurrency": tiers,
        "duration_seconds": plan["duration"],
        "cooldown_seconds": plan["cooldown"],
        "read_timeout_seconds": plan["read_timeout"],
        "max_tokens": plan["max_tokens"],
        "min_success_ratio": plan["min_success_ratio"],
        "tier_duration_low": plan.get("tier_duration_low"),
        "tier_duration_low_max_conc": plan.get("tier_duration_low_max_conc"),
        # LIMIT_BREAK 业务键 (与老 6 场景同 pattern)
        "limit_break_sid": sid,
        "limit_break_kind": kind,
        "limit_break_model": PLATFORM_MODEL_NAME,
        "limit_break_seed_tiers": tiers,
        "limit_break_step": step,
        "limit_break_starting_step": plan.get("starting_step"),
        "limit_break_advisory_cap": plan.get("advisory_cap"),
        "limit_break_hard_cap": plan.get("hard_cap"),
        "limit_break_runner": "ssh_evalscope_adaptive_tier_runner",
        "limit_break_results_dir": plan["outputs_dir"],
        "limit_break_plan_path": f"/root/perftest/all_v2/plans/KIMI_PRO/{sid}.json",
    }
    if kind == "WATER_DS":
        cfg["prompt"] = plan["prompt"]
    else:
        cfg["system_scale"] = plan["system_scale"]
        cfg["think_time"] = plan["think_time"]
    return {
        "name": f"[LIMIT_BREAK] {PLATFORM_MODEL_NAME} {kind_zh}形态首测极限探 "
                f"(c{tiers[0]} 翻倍→c{tiers[-1]} 后 +{step}, 自适应停)",
        "category": "llm",
        "description": "\n".join(desc_lines),
        "thresholds": {},
        "folder_id": folder_id,
        "config": cfg,
    }


def main() -> None:
    plans_root = HERE / "plans" / "KIMI_PRO"
    plan_files = sorted(plans_root.glob("S-KIMI_PRO-*-LIMIT.json"))
    if not plan_files:
        print("no KIMI_PRO plans found", file=sys.stderr)
        sys.exit(1)

    folder_id = find_limit_break_folder() or LIMIT_BREAK_FOLDER
    print(f"[folder] → {folder_id}")

    skip = existing_names()
    created, skipped = [], []
    for fp in plan_files:
        plan = json.loads(fp.read_text(encoding="utf-8"))
        payload = build_scenario_payload(plan, folder_id)
        if payload["name"] in skip:
            skipped.append(payload["name"])
            print(f"[skip] 已存在: {payload['name']}")
            continue
        out = http_json("POST", f"{API}/projects/{PROJECT}/perf-scenarios", payload)
        created.append((out["identifier"], out["name"]))
        print(f"[create] {out['identifier']}  {out['name']}")

    print()
    print(f"== 汇总 == 新建 {len(created)}, 跳过 {len(skipped)}")
    for ident, name in created:
        print(f"  + {ident}  {name}")
    for n in skipped:
        print(f"  = {n}")


if __name__ == "__main__":
    main()
