#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI/GLM/DS/KIMI_PRO 四模型 v2 复测 plan → 平台资产管理统一注册脚本.

用法:
    python _register_v2_plans_to_platform.py KIMI              # 只注册 KIMI 文件夹
    python _register_v2_plans_to_platform.py GLM DS            # 一次多个
    python _register_v2_plans_to_platform.py all               # KIMI + GLM + DS + KIMI_PRO
    python _register_v2_plans_to_platform.py all --dry-run    # 干跑不 post/patch

幂等:
- 如果平台已存在同 folder + 同 name 的场景, 走 PATCH 全量覆写
- 否则 POST 新建
- 重复跑结果收敛 (第二次: 0 POST, N PATCH, 0 fail)

数据源:
- sweep/plans/{KEY}/*.json          原 v2 plan
- scenario_design/kimi-k3.1-pro/plans/*.json  (KIMI_PRO 专属源, 不从 sweep 读)

CHOKE 补档规则:
- KIMI / KIMI_PRO: 磁盘无 CHOKE, 本脚本生成 (沿 DS 模板, 挂 needs_review_after_limit_break=true)
- GLM / DS: 磁盘已有, 直接注册; 不额外加 needs_review 标记 (因为 DS/GLM 当时已经跑得动)
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERFTEST = HERE.parent
sys.path.insert(0, str(PERFTEST))
from creds import API_KEYS, CONC_LIMITS, MODEL_IDS  # noqa: E402

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
DRY_RUN = "--dry-run" in sys.argv

# 模型元数据 (2026-11-12 14:36 从 sweep/plans + 平台 folders 对齐)
MODELS = {
    "KIMI": {
        "folder_id": "7558f6c0-65a9-4920-b959-7bef452a6af9",
        "folder_name": "kimi-k3",
        "model_id": MODEL_IDS["KIMI"],            # "Kimi-K3"
        "platform_model": "kimi-k3",              # 平台惯例小写
        "plans_dir": PERFTEST / "sweep" / "plans" / "KIMI",
        "water": 128,                              # 老 KIMI 人工水位
        "results_dirname": "results",              # KIMI 没单独 results dir, 跑在公共 results/
        "choke_in_plans": False,                   # KIMI 磁盘没有 CHOKE, 需要补
    },
    "GLM": {
        "folder_id": "4d66a26d-3461-4495-b0b1-60fd9d5e378c",
        "folder_name": "glm-5.3",
        "model_id": MODEL_IDS["GLM"],              # "GLM-5.3"
        "platform_model": "glm-5.3",
        "plans_dir": PERFTEST / "sweep" / "plans" / "GLM",
        "water": 288,
        "results_dirname": "results",
        "choke_in_plans": True,
    },
    "DS": {
        "folder_id": "e170c44d-6232-4569-872e-cc75d4f68f43",
        "folder_name": "deepseek-v4.1-flash",
        "model_id": MODEL_IDS["DS"],               # "Deepseek-V4.1-Flash"
        "platform_model": "deepseek-v4.1-flash",
        "plans_dir": PERFTEST / "sweep" / "plans" / "DS",
        "water": 160,
        "results_dirname": "results",
        "choke_in_plans": True,
    },
    "KIMI_PRO": {
        "folder_id": "ea041faa-9109-4212-a671-e7bf9c4185ac",
        "folder_name": "kimi-k3.1-pro",
        "model_id": "Kimi-K3.1-Pro",
        "platform_model": "kimi-k3.1-pro",
        "plans_dir": HERE / "kimi-k3.1-pro" / "plans",
        "water": 128,                              # 沿 K3, 撞线后回填
        "results_dirname": "results_kimi_pro_v2",  # 独立结果目录
        "choke_in_plans": True,                    # 已经手工生成过 (见 _register_kimi_pro_plans_to_platform.py)
    },
}


def http_json(method: str, url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", "X-User-Id": "admin"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"{method} {url} → {e.code}: {body}") from e


def patch_choke_if_missing(model: str, meta: dict) -> None:
    """KIMI 当年水位=顶被拦, plans/<KIMI>/ 没有 CHOKE — 从 DS 模板生成补档."""
    plans_dir = meta["plans_dir"]
    target = plans_dir / f"S-{model}-CHOKE.json"
    if meta["choke_in_plans"] or target.exists():
        return
    # 从 DS 模板生成 (沿 DS/GLM 用同款 prompt)
    tpl = json.load(open(PERFTEST / "sweep" / "plans" / "DS" / "S-DS-CHOKE.json", encoding="utf-8"))
    per_key_lim, total_lim = CONC_LIMITS[model]
    tpl.update({
        "sid": f"S-{model}-CHOKE",
        "model": meta["model_id"],
        "per_key_limit": per_key_lim,
        "water_conc": meta["water"],
        "outputs_dir": "/root/perftest/all_v2/results" if model != "KIMI_PRO" else "/root/perftest/all_v2/results_kimi_pro_v2",
        "needs_review_after_limit_break": True,
        "notes": {
            "review_required": f"{model} 当年 water={meta['water']} = 总顶 {total_lim} × 0.67, 无超水位空间, "
                                f"按用户复核要求生成; 撞线回填后是否执行由 guard 决定",
            "guard_hint": "choke_runner 跑前看 water_conc<=(cap/1.6), 否则跳过",
            "template_source": "sweep/plans/DS/S-DS-CHOKE.json (结构与字段参照)",
        },
    })
    if model == "KIMI_PRO":
        tpl["model_key"] = "KIMI_PRO"
    json.dump(tpl, open(target, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"  +补档 {target.relative_to(PERFTEST)}")


def scenario_blurb(plan: dict) -> str:
    """平台前台中文一句话说明 (沿 K3.1-Pro 模板)."""
    sc = plan["scenario"]
    tiers = plan.get("tiers")
    if sc == "WARMUP":
        return f"小流量预热让 KV cache 起温, 首个真实档位不被冷启动偏差污染\nc={tiers[0] if tiers else '?'}  3min"
    if sc == "BASELINE":
        return "单会话参照系, 给后续多并发档当除数 (TTFT/吞吐都对它取倍数)\nc=1  2min  max_tokens=128"
    if sc in ("TTFT_GRID_SHORT", "TTFT_GRID_LONG"):
        kind = "短输入" if sc == "TTFT_GRID_SHORT" else "长输入~1k字"
        return f"TTFT 受输入长度的敏感度曲线 ({kind})\n档位 {tiers}  90s/档"
    if sc == "SOAK":
        return f"水位台阶 30min 长稳驻点 - 看缓慢泄漏/碎片化\nc={tiers[0] if tiers else '?'}  30min"
    if sc == "MIXED":
        return f"60/30/10 短中长混合负载, 接近生产真实形态\nc={plan.get('conc')}  15min"
    if sc == "BURST":
        return f"突发流量冲击: 基线 {plan.get('base_conc')} → 突发 {plan.get('burst_conc')} → 恢复, 3 cycle\n看扩容/back-pressure 平稳度"
    if sc == "LONGTEXT":
        return f"max_tokens={plan.get('max_tokens')} 长输出稳定性, 看 TTFT 漂移\n档位 {tiers}  10min/档"
    if sc == "PREFIX_CACHE":
        return f"前缀缓存命中率验证: 共享 512-token 前缀\nwater_conc={plan.get('water_conc')}  prefix_conc={plan.get('prefix_concurrency')}"
    if sc == "CHOKE":
        mark = "⚠️ needs_review" if plan.get("needs_review_after_limit_break") else "(已撞线后)"
        return f"夹紧定位: 上探 1.2/1.4/1.6×water={plan.get('water_conc')}\n{mark}"
    if sc == "WATER_DS":
        return f"数据集形态产能水位验证\n档位 {tiers} = 30/70/90% × water  13min/档"
    if sc == "WATER_AGENT":
        return f"Agent 调用形态产能水位验证 (带 system_scale 前缀)\n档位 {tiers}  13min/档  think_time={plan.get('think_time')}"
    if sc.startswith("GEN_"):
        io = plan.get("io_profile", "?")
        in_tok = plan.get("io_in_tok", 0) // 1024
        out_tok = plan.get("io_out_tok", 0) // 1024
        return f"固定 IO 矩阵: 输入 {in_tok}K tok / 输出 {out_tok}K tok\n并发梯度 {tiers}  读 prompt_file 固定字节"
    return plan.get("title", sc)


def build_description(model: str, meta: dict, plan: dict) -> str:
    sid = plan["sid"]
    lines = [
        "**[资产管理 / 不直接执行]** 本条是 SSH 压测机 `run_queue_all_v2.py` 链路的设计稿,",
        "平台侧只用于查看/编辑/版本留痕, **不**会在平台 Locust runner 里跑.",
        "",
        "## 场景目标",
        scenario_blurb(plan),
        "",
        "## 执行链路",
        f"- 本地: 平台 → 拿 config.v2_plan_json → 落盘 `{sid}.json`",
        f"- 远端: 推到 `/root/perftest/all_v2/plans/{model}/{sid}.json`",
        f"- 队列: `bash /root/perftest/all_v2/bin/start_gen_queue.sh` (K3.1-Pro 用 start_gen_queue_kimi_pro.sh)",
        f"- 结果: `{plan.get('outputs_dir')}/{sid}/` → 本地拉 sweep/{meta['results_dirname']}/ → sweep/client_report.py 出 HTML",
        "",
        "## 红线",
        "- 本地 Windows **不得**直连生产网关 39.107.51.102:50002, 一律从 101.201.72.11 发起",
        f"- 档位必须过 guard_tiers(cap_of('{model}')) 守卫",
    ]
    return "\n".join(lines)


def build_config(model: str, meta: dict, plan: dict) -> dict:
    """平台 schema 必备 + 资产管理 v2_plan_json 完整嵌入."""
    tiers = plan.get("tiers")
    if tiers and isinstance(tiers, list) and 2 <= len(tiers) <= 10:
        concurrency_field = sorted({int(t) for t in tiers})
    elif tiers:
        concurrency_field = int(max(tiers))
    else:
        concurrency_field = int(plan.get("conc") or plan.get("water_conc")
                                or plan.get("burst_conc") or 1)
    duration_s = int(plan.get("duration") or 600)
    duration_s = max(5, min(duration_s, 3600))
    cooldown_s = int(plan.get("cooldown") or 20)
    cooldown_s = max(0, min(cooldown_s, 300))
    max_tokens = int(plan.get("max_tokens") or 512)
    max_tokens = max(1, min(max_tokens, 4096))

    cfg = {
        "model": meta["platform_model"],
        "api_key": API_KEYS["K1"],
        "base_url": "http://39.107.51.102:50002/v1",
        "pricing": {"input_per_1m": None, "cached_per_1m": None, "output_per_1m": None},
        "concurrency": concurrency_field,
        "duration_seconds": duration_s,
        "cooldown_seconds": cooldown_s,
        "max_tokens": max_tokens,
        "min_success_ratio": plan.get("min_success_ratio", 0.95),
        # 资产管理核心
        "v2_plan_json": json.dumps(plan, ensure_ascii=False, indent=1),
        "v2_plan_sid": plan["sid"],
        "v2_plan_scenario": plan["scenario"],
        "v2_plan_runner": plan.get("runner"),
        "v2_plan_tiers": tiers,
        "v2_per_key_limit": plan.get("per_key_limit"),
        "v2_api_keys_count": len(plan.get("api_keys", [])),
        "v2_results_dir": plan.get("outputs_dir"),
        "v2_plan_path_remote": f"/root/perftest/all_v2/plans/{model}/{plan['sid']}.json",
        # 原始数值留存 (防 normalize 截断后失真)
        "v2_max_tokens_orig": plan.get("max_tokens"),
        "v2_duration_seconds_orig": plan.get("duration"),
        "v2_read_timeout_seconds": plan.get("read_timeout"),
    }
    for k in ("prompt", "think_time", "system_scale", "workloads", "io_profile",
              "io_in_tok", "io_out_tok", "prompt_file", "prompt_lines", "report_group",
              "discard_s", "measure_s", "min_success_requests",
              "ttft_baseline_ms", "ttft_baseline_conc", "ttft_drift_threshold",
              "kv_hit_drop_threshold",
              "base_conc", "base_s", "burst_conc", "burst_s", "recovery_s", "cycles",
              "use_ramp", "water_conc", "choke_ratios", "prefix_concurrency",
              "wait_between_round_s",
              "needs_review_after_limit_break"):
        if k in plan:
            cfg[k] = plan[k]
    return cfg


def register_model(model: str) -> None:
    meta = MODELS[model]
    plans_dir = meta["plans_dir"]
    if not plans_dir.is_dir():
        print(f"[{model}] !! 计划目录不存在 {plans_dir}", file=sys.stderr)
        return
    # 1. CHOKE 补档
    patch_choke_if_missing(model, meta)
    # 2. 拉已有场景
    items = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios?limit=500").get("items", [])
    by_name = {s.get("name"): s for s in items if s.get("folder_id") == meta["folder_id"]}

    # 3. 逐 plan 处理
    plan_files = sorted(plans_dir.glob("S-*.json"))
    print(f"[{model:10s}] {len(plan_files)} 份 plan → folder={meta['folder_name']}")
    n_post, n_patch = 0, 0
    for fp in plan_files:
        plan = json.loads(fp.read_text(encoding="utf-8"))
        name = plan.get("title", plan["scenario"])
        hit = by_name.get(name)
        payload = {
            "name": name,
            "category": "llm",
            "description": build_description(model, meta, plan),
            "thresholds": {},
            "folder_id": meta["folder_id"],
            "config": build_config(model, meta, plan),
        }
        if DRY_RUN:
            tag = "PATCH" if hit else "POST"
            print(f"  ~(dry) {tag}  {plan['sid']:35s}  {name[:50]}")
            continue
        try:
            if hit is None:
                out = http_json("POST", f"{API}/projects/{PROJECT}/perf-scenarios", payload)
                print(f"  +POST  {out.get('identifier'):7s}  {plan['sid']:35s}  {name[:50]}")
                n_post += 1
            else:
                out = http_json("PATCH",
                                f"{API}/projects/{PROJECT}/perf-scenarios/{hit['id']}",
                                payload)
                print(f"  ~PATCH {hit.get('identifier'):7s}  {plan['sid']:35s}  {name[:50]}")
                n_patch += 1
        except Exception as e:
            print(f"  FAIL {plan['sid']}: {e}", file=sys.stderr)
    print(f"  ⇒ POST={n_post}  PATCH={n_patch}\n")


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not args or args == ["all"]:
        keys = list(MODELS.keys())
    else:
        keys = [k.upper() for k in args]
    for k in keys:
        if k not in MODELS:
            print(f"unknown model: {k}", file=sys.stderr)
            continue
        register_model(k)


if __name__ == "__main__":
    main()
