#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""K3.1-Pro 全场景复测 → 平台资产管理注册脚本 (v2)

定位:
  平台 = 资产管理前端 (设计文档/脚本/历史归档/编辑/版本记录)
  SSH 压测机 = 真正执行引擎 (evalscope / run_queue_all_v2.py / tier_runner)
  平台**不**直接压测, config.concurrency 等 normalize 字段只是占位/展示, 真实
  plan JSON 原文完整嵌在 config.v2_plan_json 里, 推压测机时落盘即跑.

跑法:
  python _register_kimi_pro_plans_to_platform.py            # 已存在则 PATCH 内容物
  python _register_kimi_pro_plans_to_platform.py --force-new # 全部新建 (新建并重编号)

效果:
  - 已存在 (按 name unique 判断, idempotent): PATCH 全量内容物 (description/config)
    编号不变 (PS-050..PS-069 不退位)
  - 不存在: POST 创建
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import API_KEYS  # noqa: E402

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
KIMI_PRO_FOLDER = "ea041faa-9109-4212-a671-e7bf9c4185ac"

PLATFORM_MODEL_NAME = "kimi-k3.1-pro"
PRICING_PRO = {"input_per_1m": None, "cached_per_1m": None, "output_per_1m": None}
PLANS_DIR = HERE / "plans"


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


def pull_all() -> list[dict]:
    d = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios?limit=500")
    return d.get("items") or []


def scenario_blurb(plan: dict) -> str:
    """生成给前台"一眼看懂在干什么"的中文摘要, 不写 description 重复 name."""
    sc = plan["scenario"]
    tiers = plan.get("tiers")
    parts = []
    if sc == "WARMUP":
        parts.append("小流量预热让 KV cache 起温, 首个真实档位不被冷启动偏差污染")
        parts.append(f"单档 c={tiers[0] if tiers else '?'}  3min  max_tokens={plan.get('max_tokens')}")
    elif sc == "BASELINE":
        parts.append("单会话参照系, 给后续多并发档当除数 (TTFT/吞吐都对它取倍数)")
        parts.append("c=1  2min  max_tokens=128")
    elif sc in ("TTFT_GRID_SHORT", "TTFT_GRID_LONG"):
        kind = "短输入" if sc == "TTFT_GRID_SHORT" else "长输入~1k字"
        parts.append(f"TTFT 受输入长度的敏感度曲线 ({kind}) - 撞线后生产侧选档的依据之一")
        parts.append(f"档位 {tiers}  90s/档")
    elif sc == "SOAK":
        parts.append("水位台阶 30min 长稳驻点 - 全场景里唯一保留 30min 窗的, 看缓慢泄漏/碎片化")
        parts.append(f"c={tiers[0] if tiers else '?'}  30min")
    elif sc == "MIXED":
        parts.append("60/30/10 短中长混合负载, 更接近生产真实形态")
        parts.append(f"c={plan.get('conc')}  15min")
    elif sc == "BURST":
        parts.append("突发流量冲击: 基线 19 → 突发 128 → 恢复, 3 个 cycle")
        parts.append("看扩容/back-pressure 是否平稳, 不出现雪崩")
    elif sc == "LONGTEXT":
        parts.append("max_tokens=8000 长输出稳定性 (像创作类业务), 看 TTFT 漂移")
        parts.append(f"档位 {tiers}  10min/档  discard 120s")
    elif sc == "PREFIX_CACHE":
        parts.append("前缀缓存命中率验证: 共享 512-token 前缀, 看 KV cache 命中率是否到预期")
        parts.append(f"water_conc={plan.get('water_conc')}  prefix_concurrency={plan.get('prefix_concurrency')}")
    elif sc == "CHOKE":
        parts.append("夹紧定位: 上探 1.2/1.4/1.6×水位, 看真实产能拐点出现位置")
        parts.append("⚠️ needs_review_after_limit_break=true, 撞线前不执行")
    elif sc == "WATER_DS":
        parts.append("数据集形态产能水位验证 (短 prompt 数据集, 不带系统前缀)")
        parts.append(f"档位 {tiers} = 30/70/90% × water 128  13min/档 (180s 弃窗 + 600s 有效窗)")
    elif sc == "WATER_AGENT":
        parts.append("Agent 调用形态产能水位验证 (带 system_scale=1600 前缀, 更接近真实业务)")
        parts.append(f"档位 {tiers} = 30/70/90% × water 128  13min/档  think_time={plan.get('think_time')}")
    elif sc and sc.startswith("GEN_"):
        io = plan.get("io_profile", "?")
        in_tok = plan.get("io_in_tok", 0) // 1024
        out_tok = plan.get("io_out_tok", 0) // 1024
        parts.append(f"固定 IO 矩阵: 输入 {in_tok}K tok / 输出 {out_tok}K tok")
        parts.append(f"并发梯度 {tiers}  读 prompt_file 固定字节, 与 K3 同一份语料便于横比")
    return "\n".join(parts) or plan.get("title", sc)


def build_description(plan: dict) -> str:
    sid = plan["sid"]
    sc = plan["scenario"]
    lines = [
        f"**[资产管理 / 不直接执行]** 本条是 SSH 压测机 `run_queue_all_v2.py` 链路的设计稿,",
        f"平台侧只用于查看/编辑/版本留痕, **不**会在平台 Locust runner 里跑.",
        "",
        f"## 场景目标",
        scenario_blurb(plan),
        "",
        f"## 执行链路",
        f"- 本地: 平台 → 拿 config.v2_plan_json → 落盘 `{sid}.json`",
        f"- 远端: 推到 `/root/perftest/all_v2/plans/KIMI_PRO/{sid}.json`",
        f"- 队列: `bash /root/perftest/all_v2/bin/start_gen_queue_kimi_pro.sh`",
        f"- 结果: `{plan.get('outputs_dir')}/{sid}/` → 本地拉 sweep/results_kimi_pro_v2/ → sweep/client_report.py 出 HTML",
        "",
        f"## 红线",
        f"- 本地 Windows **不得**直连生产网关 39.107.51.102:50002, 一律从 101.201.72.11 发起",
        f"- 档位必须过 guard_tiers(cap_of('KIMI_PRO')) 守卫",
    ]
    return "\n".join(lines)


def build_config(plan: dict) -> dict:
    """平台 schema 友好 + 完整资产化:
    - 必备 normalize 字段: model/api_key/base_url/concurrency/duration_seconds/max_tokens
      (只作展示/编辑用, 平台 normalize 校验不通过会被拒)
    - 资产化字段: v2_plan_json 完整原始 plan JSON 字符串 + v2_plan_meta 元信息
    """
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
        # 平台 schema 必备
        "model": PLATFORM_MODEL_NAME,
        "api_key": API_KEYS["K1"],
        "base_url": "http://39.107.51.102:50002/v1",
        "pricing": PRICING_PRO,
        "concurrency": concurrency_field,
        "duration_seconds": duration_s,
        "cooldown_seconds": cooldown_s,
        "max_tokens": max_tokens,
        # 平台 schema 可选
        "min_success_ratio": plan.get("min_success_ratio", 0.95),
        # ── 资产管理核心: plan JSON 原文 (推压测机时落盘即跑) ──
        "v2_plan_json": json.dumps(plan, ensure_ascii=False, indent=1),
        # 展示/编辑辅助字段 (与 K3 老 11 条保持同构风格)
        "v2_plan_sid": plan["sid"],
        "v2_plan_scenario": plan["scenario"],
        "v2_plan_runner": plan.get("runner"),
        "v2_plan_tiers": tiers,
        "v2_per_key_limit": plan.get("per_key_limit"),
        "v2_api_keys_count": len(plan.get("api_keys", [])),
        "v2_results_dir": plan.get("outputs_dir"),
        "v2_plan_path_remote": f"/root/perftest/all_v2/plans/KIMI_PRO/{plan['sid']}.json",
        # 原始数值留存 (防 normalize 截断后失真)
        "v2_max_tokens_orig": plan.get("max_tokens"),
        "v2_duration_seconds_orig": plan.get("duration"),
        "v2_read_timeout_seconds": plan.get("read_timeout"),
    }
    # 选择性透出原 plan 的可读参数 (方便在平台 UI 上直接编辑)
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


def build_payload(plan: dict, existing: dict | None) -> dict:
    return {
        "name": (existing or {}).get("name") or plan.get("title", plan["scenario"]),
        "category": "llm",
        "description": build_description(plan),
        "thresholds": {},
        "folder_id": KIMI_PRO_FOLDER,
        "config": build_config(plan),
    }


def main() -> None:
    force_new = "--force-new" in sys.argv
    plan_files = sorted(PLANS_DIR.glob("S-KIMI_PRO-*.json"))
    if not plan_files:
        print(f"no plans found", file=sys.stderr)
        sys.exit(1)

    existing = pull_all()
    by_name = {s.get("name"): s for s in existing if s.get("folder_id") == KIMI_PRO_FOLDER}

    created, patched, skipped = [], [], []
    for fp in plan_files:
        plan = json.loads(fp.read_text(encoding="utf-8"))
        title = plan.get("title", plan["scenario"])
        hit = by_name.get(title) if not force_new else None
        payload = build_payload(plan, hit)
        if hit is None:
            out = http_json("POST", f"{API}/projects/{PROJECT}/perf-scenarios", payload)
            created.append((fp.name, out.get("identifier"), title))
            print(f"  +POST  {out.get('identifier'):7s}  {fp.name:40s}  {title[:50]}")
        else:
            out = http_json(
                "PATCH",
                f"{API}/projects/{PROJECT}/perf-scenarios/{hit['id']}",
                payload,
            )
            patched.append((fp.name, hit.get("identifier"), title))
            print(f"  ~PATCH {hit.get('identifier'):7s}  {fp.name:40s}  {title[:50]}")

    print()
    print(f"== 汇总 == POST={len(created)}  PATCH={len(patched)}  skip={len(skipped)}")
    print(f"folder = {KIMI_PRO_FOLDER} (kimi-k3.1-pro)")
    if created:
        print("新编号:")
        for _, ident, _ in created:
            print(f"  {ident}")
    if patched:
        print("更新编号:")
        for _, ident, _ in patched:
            print(f"  {ident}")


if __name__ == "__main__":
    main()
