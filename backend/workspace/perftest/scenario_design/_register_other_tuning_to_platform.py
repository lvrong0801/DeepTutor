#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 scenario_design/other/ 下的"单场景、跨模型、非批量"资产注册到平台 other 文件夹.

用途:
- 替代"硬塞 _register_v2_plans_to_platform.py"的脏做法
- 一次只处理 scenario_design/other/<purpose>/<sid>.json
- 已存在则 PATCH 兜底 (幂等)

用法:
    # 干跑 (不发请求)
    python _register_other_tuning_to_platform.py --dry-run

    # 注册 / 更新单个 sid
    python _register_other_tuning_to_platform.py --sid S-KIMI-TUNING_80K92_700

    # 扫 other/ 下所有 *plans*/S-*.json 全量注册
    python _register_other_tuning_to_platform.py --all
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
OTHER_DIR = HERE / "other"
FOLDER_ID_OTHER = "f15608d7-9fc1-4144-9d2b-10c7eee62e99"
API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"

DESCRIPTION_PREFIX = "[资产管理 / 不直接执行]"


def http_json(method: str, url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8", "X-User-Id": "admin"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        raise RuntimeError(f"{method} {url} → {e.code}: {body}") from e


def list_existing_in_folder(folder_id: str) -> dict[str, dict]:
    """{scenario_name: row}"""
    # list_scenarios 返回 {"total": N, "items": [...]}, 不是 PaginatedResponse
    url = f"{API}/projects/{PROJECT}/perf-scenarios?folder_id={folder_id}&page_size=200"
    resp = http_json("GET", url)
    rows = resp.get("items") or []
    return {r["name"]: r for r in rows}


def find_plan_files(sid: str | None) -> list[Path]:
    """按 sid 找 plan, 或扫 other/ 下所有 plans*/S-*.json.

    若同目录里既有 <sid>.json 又有 <sid>_SWEEP.json,
    **优先 SWEEP 版**(并发-性能曲线扫描版).
    """
    if sid:
        exact = OTHER_DIR.glob(f"*/{sid}.json")
        sweep = OTHER_DIR.glob(f"*/{sid}_SWEEP.json")
        sweep_hits = sorted(sweep)
        if sweep_hits:
            return sweep_hits
        return sorted(exact)
    return sorted(OTHER_DIR.glob("plans*/S-*.json"))


# 平台 config 里展示出来的"该场景附带资产文件清单"
# 目的: 让人在前端 config 视图里直接看到 "这条场景还需要哪些脚本/docs 配合",
# 而不是只能看到 plan JSON 一行 prompt_file 不知道起手.
ASSET_ROLE = {
    "make_kimi_tuning_80k92_700_prompts.py": "prompt 生成器: 73.6K 共享 + 6.4K 唯一后缀",
    "preflight_check.py": "跑前命中率校验: 92% 命中是否达成 (必备护栏)",
    "run_sweep.py": "档位调度器: 逐档调 tier_runner + 命中率三色护栏",
    "README.md": "场景设计说明 + 跑法",
    "S-KIMI-TUNING_80K92_700.REGISTER.md": "通用注册底稿",
    "S-KIMI-TUNING_80K92_700.OTHER_FOLDER.md": "挂到平台 other 文件夹指引",
    "KIMI_TUNING_80K92_700.sample.txt": "本地 prompt 样本 (3 行, ~80K tokens/行)",
}


def _scan_assets(plan_path: Path) -> list[dict]:
    """扫 plan 所在目录, 把每个资产文件连同角色记录到 list of {name, role, size}."""
    assets = []
    for p in sorted(plan_path.parent.iterdir()):
        if p.name == plan_path.name:                  # 跳过 plan 自己
            continue
        if p.name.startswith("."):                    # 跳过隐藏
            continue
        if p.suffix == ".pyc" or p.is_dir():
            continue
        assets.append({
            "name": p.name,
            "role": ASSET_ROLE.get(p.name, "其他资产"),
            "size": p.stat().st_size,
        })
    return assets


def plan_to_payload(plan: dict, plan_path: Path, category: str = "llm") -> dict:
    """把 v2 计划 JSON 转成平台 TudorScenario create/patch payload.

    category: llm(默认, sweep/evalscope 类大模型压测) | agent | business
    对场景 TUNING 这种 sweep/evalscope 设计, 用 llm.
    """
    notes = plan.get("notes") or {}
    title = plan.get("title", plan.get("sid"))
    assets = _scan_assets(plan_path)
    assets_summary = ", ".join(a["name"] for a in assets)

    return {
        "name": plan["sid"],
        "category": category,
        "description": (
            f"{DESCRIPTION_PREFIX} {title}"
            f". prompt_file 走压测机绝对路径 {plan.get('prompt_file', '<unset>')}"
            f". scripts 在 scenario_design/other/{plan_path.parent.name}/"
            f". 资产清单: {assets_summary}"
        ),
        "folder_id": FOLDER_ID_OTHER,
        "config": {
            "model": plan.get("model", "").lower(),
            "runner": plan.get("runner", "sweep"),
            "v2_plan_json": plan,  # 完整嵌一份 plan
            "expected_avg_in_tokens": notes.get("expected_avg_in_tokens"),
            "expected_avg_out_tokens": notes.get("expected_avg_out_tokens"),
            "expected_hit_rate": notes.get("expected_hit_rate"),
            "prompt_file": plan.get("prompt_file"),
            "outputs_dir": plan.get("outputs_dir"),
            "asset_location": f"backend/workspace/perftest/scenario_design/other/{plan_path.parent.name}/",
            "assets": assets,
            "notes": {
                "source": f"scenario_design/other/{plan_path.parent.name}/",
                "platform_folder": "other",
                "folder_id": FOLDER_ID_OTHER,
                "goal": notes.get("goal"),
                "design": notes.get("design"),
                "source_note": notes.get("source"),
            },
        },
    }


def register_one(plan_path: Path, dry: bool, category: str = "llm") -> tuple[str, str]:
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    payload = plan_to_payload(plan, plan_path, category=category)

    if dry:
        return ("dry", sid)

    existing = list_existing_in_folder(FOLDER_ID_OTHER)
    if sid in existing:
        row_id = existing[sid]["id"]
        http_json("PATCH", f"{API}/projects/{PROJECT}/perf-scenarios/{row_id}", payload)
        return ("patched", sid)
    http_json("POST", f"{API}/projects/{PROJECT}/perf-scenarios", payload)
    return ("posted", sid)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sid", help="指定单个 sid, 例如 S-KIMI-TUNING_80K92_700")
    ap.add_argument("--all", action="store_true", help="注册 other/ 下所有 plans*/S-*.json")
    ap.add_argument("--category", default="llm", choices=["llm", "agent", "business"],
                    help="perf_scenario 分类, 默认 llm")
    ap.add_argument("--dry-run", action="store_true", help="干跑不发请求")
    args = ap.parse_args()

    if not args.sid and not args.all:
        ap.error("--sid 或 --all 必选一个")

    if not OTHER_DIR.exists():
        print(f"[FAIL] {OTHER_DIR} 不存在");
        return 1

    plan_files = find_plan_files(args.sid)
    if not plan_files:
        print(f"[FAIL] 没找到 plan: sid={args.sid!r} in {OTHER_DIR}/plans*/")
        return 2

    print(f"other/ 下待注册 plan 文件:")
    for p in plan_files:
        print(f"  - {p.relative_to(OTHER_DIR)}")

    n_post, n_patch, n_dry, n_fail = 0, 0, 0, 0
    for plan_path in plan_files:
        try:
            kind, sid = register_one(plan_path, dry=args.dry_run, category=args.category)
            if kind == "posted":
                n_post += 1
                print(f"  [POST] 将 {sid} 挂到 other 文件夹")
            elif kind == "patched":
                n_patch += 1
                print(f"  [PATCH] {sid} 已存在, 已覆写")
            else:
                n_dry += 1
                print(f"  [DRY] {sid} (未发请求)")
        except Exception as e:
            n_fail += 1
            print(f"  [FAIL] {plan_path}: {e}")

    print(f"\n结果: posted={n_post} patched={n_patch} dry={n_dry} fail={n_fail}")
    if n_fail:
        return 3
    if not args.dry_run:
        # 打印 other 文件夹当前场景清单
        rows = list_existing_in_folder(FOLDER_ID_OTHER)
        print(f"\n当前 other 文件夹下共 {len(rows)} 条场景:")
        for name in sorted(rows):
            print(f"  - {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
