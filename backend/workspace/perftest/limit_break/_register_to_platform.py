"""把 LIMIT_BREAK 6 个 plan 注册到 DeepTutor testlab 的 perf_scenarios 表(平台侧占位记录)。

目的:
- 场景管理 UI 能看到这 6 个极限并发探场景, 跟现有 PS-xxx 并列
- PG 持久化, 平台将来部署到 Linux 服务器时数据随库走

注意:
- 这是占位记录, 真正压测执行还是 SSH 压测机 nohup bash limit_break_run.sh,
  不是平台 runner 拉起 — description 里讲清楚以免误点 "运行"
- concurrency 就是 tiers 数组; config 里另塞 limit_break_* 业务键做永久标记
- 已存在同名场景则跳过(幂等, 可重复跑)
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
from creds import API_KEYS, MODEL_IDS  # noqa: E402

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
# 已确认的 3 个模型 folder(uuid 前缀 → 完整 uuid), 2026-11-09 拉
FOLDERS = {
    "DS": "e170c44d-6232-4569-872e-cc75d4f68f43",
    "GLM": "4d66a26d-3461-4495-b0b1-60fd9d5e378c",
    "KIMI": "7558f6c0-65a9-4920-b959-7bef452a6af9",
}
PRICING = {
    "DS": {"input_per_1m": 2, "cached_per_1m": 0.04, "output_per_1m": 8},
    "GLM": {"input_per_1m": 8, "cached_per_1m": 2, "output_per_1m": 28},
    "KIMI": {"input_per_1m": 20, "cached_per_1m": 2, "output_per_1m": 100},
}
# 平台 model 字段惯例是小写覆盖形式(看 PS-018/021/032)
PLATFORM_MODEL_NAME = {
    "DS": "deepseek-v4.1-flash",
    "GLM": "glm-5.3",
    "KIMI": "kimi-k3",
}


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


def existing_names() -> set[str]:
    d = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios")
    return {s["name"] for s in d.get("items", [])}


def build_scenario_payload(plan: dict) -> dict:
    sid = plan["sid"]  # e.g. S-KIMI-WATER_DS-LIMIT
    mk = sid.split("-")[1]  # DS / GLM / KIMI
    kind = plan["scenario"]  # WATER_DS / WATER_AGENT
    kind_zh = "数据集" if kind == "WATER_DS" else "Agent"
    tiers = plan["tiers"]
    title = plan["title"]
    desc_lines = [
        f"LIMIT_BREAK 占位场景(SSH 压测机执行栈, 不走平台 Locust runner)",
        f"plan={sid}.json  tiers={tiers}  duration={plan['duration']}s×{len(tiers)}档  cooldown={plan['cooldown']}s",
        f"runner: evalscope TierRunner + multi-key 分片(KIMI 5 keys / DS/GLM 1 key)",
        f"执行入口: nohup bash /root/perftest/all_v2/bin/limit_break_run.sh(压测机 101.201.72.11)",
        f"结果目录: /root/perftest/all_v2/results_limit_break/{sid}/",
        f"口径: 不看 TTFT/error, 一直压到钦定硬顶; min_success_ratio=0.0 失败也跑满",
        f"rail: 网关生产 39.107.51.102:50002 红线, 严禁本地直压",
    ]
    cfg = {
        "model": PLATFORM_MODEL_NAME[mk],
        "api_key": API_KEYS["K1"],
        "base_url": "http://39.107.51.102:50002/v1",  # 生产网关钦定红线
        "pricing": PRICING[mk],
        "concurrency": tiers,
        "duration_seconds": plan["duration"],
        "cooldown_seconds": plan["cooldown"],
        "read_timeout_seconds": plan["read_timeout"],
        "max_tokens": plan["max_tokens"],
        "min_success_ratio": plan["min_success_ratio"],
        # LIMIT_BREAK 业务键, 与平台原生 sweep 区分
        "limit_break_sid": sid,
        "limit_break_kind": kind,
        "limit_break_runner": "ssh_evalscope_tier_runner",
        "limit_break_results_dir": plan["outputs_dir"],
        "limit_break_plan_path": f"/root/perftest/all_v2/plans/{mk}/{sid}.json",
    }
    if kind == "WATER_DS":
        cfg["prompt"] = plan["prompt"]
    else:
        cfg["system_scale"] = plan["system_scale"]
        cfg["think_time"] = plan["think_time"]
    return {
        "name": f"[LIMIT_BREAK] {PLATFORM_MODEL_NAME[mk]} {kind_zh}形态极限并发探 ({tiers[0]}-{tiers[-1]})",
        "category": "llm",
        "description": "\n".join(desc_lines),
        # thresholds 空 (钦定: 不判拐点)
        "thresholds": {},
        "folder_id": FOLDERS[mk],
        "config": cfg,
    }


def main() -> None:
    plans_root = HERE / "plans"
    plan_files = sorted(plans_root.glob("*/S-*-LIMIT.json"))
    if not plan_files:
        print("no plans found, run make_limit_plans.py first", file=sys.stderr)
        sys.exit(1)

    skip = existing_names()
    created, skipped = [], []
    for fp in plan_files:
        plan = json.loads(fp.read_text(encoding="utf-8"))
        payload = build_scenario_payload(plan)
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
