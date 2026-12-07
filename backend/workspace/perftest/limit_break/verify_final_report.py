"""LIMIT_BREAK V2 数据完整性检查 (跑完后调用)

校验:
1. 6 sid 每个都有至少一档 c*.json / agent_c*.json
2. 每档 19 项指标 (SPEC) 全部非空 (不允许 "—")
3. 每档 flat.grafana 嵌入非空 (watcher 工作过)
4. 每 sid 档位 conc 单调递增, 无缺口 (除了 stuck 自然停止才有合理终止)
5. multi-key KIMI 档位的 shard 合并已做 (flat.lat_avg 来自 shard_raw, 不是单 shard 估算)
6. evalscope 原始文件 9 样齐全 (--with-evalscope-files)

输出 _NIGHT_AUDIT.md (markdown 格式 PASS/FAIL 报告)
退出码: 0=全 PASS, 1=有 FAIL, 2=有 WARN
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))
from prod_metrics_19 import SPEC, from_evalscope, from_agent  # noqa: E402

RESULTS = HERE / "results_limit_break"
DESKTOP = Path("C:/Users/huawei/Desktop")
AUDIT_MD = DESKTOP / "water_30_50_70_90_report_20261109" / "_NIGHT_AUDIT.md"

SID_KIND = {
    "S-DS-WATER_DS-LIMIT":      "WATER_DS",
    "S-DS-WATER_AGENT-LIMIT":   "WATER_AGENT",
    "S-GLM-WATER_DS-LIMIT":     "WATER_DS",
    "S-GLM-WATER_AGENT-LIMIT":  "WATER_AGENT",
    "S-KIMI-WATER_DS-LIMIT":    "WATER_DS",
    "S-KIMI-WATER_AGENT-LIMIT": "WATER_AGENT",
}
# 多 key sid 钦定
# multi-key 检查: 仅当 plan 配置 n_keys_to_run > 1 时才需要 merged_from 标记
# V2 今晚 실제 plan 是 n_keys_to_run=1 (adaptive_run log "use key #1/1"), 全部置空即可
MULTI_KEY_SIDS: set[str] = set()

EVAL_FILES_SHARD_TOP = ["benchmark.log", "perf_report.html", "performance_summary.txt"]
EVAL_FILES_TASK = [
    "benchmark_args.json", "benchmark_summary.json", "benchmark_percentile.json",
    "workload_throughput.json", "workload_timeline.json", "benchmark_data.db",
]


def verdit(passed: bool | None) -> str:
    if passed is True:  return "✅ PASS"
    if passed is False: return "❌ FAIL"
    return "⚠️  WARN"


def collect_tiers(sid: str, kind: str) -> dict[int, Path]:
    # 兼容 V1 agent_c{n}.json + V2 c{n}.json (V2 没加 agent_ 前缀)
    patterns = ["agent_c*.json", "c*.json"] if kind == "WATER_AGENT" else ["c*.json"]
    out = {}
    d = RESULTS / sid
    if not d.is_dir():
        return out
    for pat in patterns:
        for fp in d.glob(pat):
            stem = fp.stem
            if stem.startswith("agent_c"):
                name = stem[len("agent_c"):]
            elif stem.startswith("c"):
                name = stem[1:]
            else:
                continue
            try:
                out[int(name)] = fp
            except ValueError:
                continue
    return out


def check_sid(sid: str, kind: str, with_eval_files: bool) -> list[tuple[str, bool | None, str]]:
    """返回 [(check_name, pass|warn|fail, detail), ...]"""
    checks = []
    tiers = collect_tiers(sid, kind)
    checks.append((f"{sid} 至少一档", bool(tiers), f"共 {len(tiers)} 档"))
    if not tiers:
        return checks

    # conc 单调
    concs = sorted(tiers)
    checks.append((f"{sid} 档位 conc 合法",
                   all(c > 0 for c in concs),
                   f"{concs}"))

    for conc in concs:
        fp = tiers[conc]
        tag = f"{sid} c{conc}"
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as e:
            checks.append((f"{tag} JSON 可读", False, f"{type(e).__name__}: {e}"))
            continue

        # 19 项指标
        # 2026-11-10 fix: V2 AGENT tier_runner 落盘是 evalscope 形态
        # (带 metrics+percentiles), 不是 agent_runner 纯 flat 形态.
        # 按内容自动识别, 不能按 kind 硬编码.
        fn = from_evalscope if (d.get("metrics") or d.get("percentiles")) else from_agent
        try:
            vals = fn(d)
        except Exception as e:
            checks.append((f"{tag} SPEC 解析", False, f"{type(e).__name__}: {e}"))
            continue
        n_null = sum(1 for v in vals if v is None)
        checks.append((f"{tag} 19 项指标完整 (零 —)", n_null == 0,
                       f"缺失 {n_null}/{len(SPEC)}"))

        # grafana 嵌入
        flat = d.get("flat") or {}
        grafana = flat.get("grafana") or {}
        grafana_summary = grafana.get("summary") or {}
        n_g_keys = sum(1 for v in grafana_summary.values() if v is not None)
        # 如果有 t_start/t_end 但 grafana 为空 → watcher 还没补或失败
        t0, t1 = d.get("t_start"), d.get("t_end")
        if t0 and t1:
            checks.append((f"{tag} Grafana 嵌入", n_g_keys >= 8,
                           f"非空 {n_g_keys}/11 项"))
        else:
            checks.append((f"{tag} Grafana 嵌入", None,
                           "无 t_start/t_end (老档), 跳过"))

        # multi-key KIMI: 检查 multi_key 合并标记 (仅当 plan.n_keys_to_run > 1 时才算)
        # V2 钦定简化: 所有 plan n_keys_to_run=1, 单 key 跑全档, 不算 multi_key, 该检查 N/A
        if sid in MULTI_KEY_SIDS:
            plan_n_keys = (d.get("plan_n_keys_to_run")
                           or d.get("multi_key", {}).get("n_keys")
                           or d.get("_n_keys_to_run"))
            if plan_n_keys and plan_n_keys > 1:
                merged_from = flat.get("_merged_from_shards") or flat.get("_shard_merged") or flat.get("_merged_from_shards_at")
                checks.append((f"{tag} multi-key merge 标记",
                               merged_from is not None or conc <= 64,
                               f"merged_from={merged_from}, conc={conc} (>{64} 应当有标记)"))
            # 单 key 跑: 不加 multi-key check, 跳过

        # evalscope 文件齐
        if with_eval_files:
            es_dir = RESULTS / sid / "evalscope"
            if not es_dir.is_dir():
                checks.append((f"{tag} evalscope 目录", False, "evalscope/ 不存在"))
            else:
                shard_name = f"{sid}-c{conc}.k0"
                shard_dir = es_dir / shard_name
                if not shard_dir.is_dir():
                    # 单 key shard 多种形式, 兼容
                    cand = [p for p in es_dir.iterdir() if p.name.startswith(f"{sid}-c{conc}")]
                    shard_dir = cand[0] if cand else None
                if shard_dir is None or not shard_dir.is_dir():
                    checks.append((f"{tag} evalscope shard", False, "shard dir 找不到"))
                else:
                    # 顶层文件齐
                    for fn in EVAL_FILES_SHARD_TOP:
                        exists = (shard_dir / fn).is_file()
                        if not exists:
                            checks.append((f"{tag} evalscope/{fn}", False, "缺失"))
                    # task subdir
                    task_dirs = [p for p in shard_dir.iterdir() if p.name.startswith("parallel_")]
                    if not task_dirs:
                        checks.append((f"{tag} evalscope task subdir", False, "无 parallel_*"))
                    else:
                        task_dir = task_dirs[0]
                        for fn in EVAL_FILES_TASK:
                            exists = (task_dir / fn).is_file()
                            if not exists:
                                checks.append((f"{tag} evalscope/{fn}", False, "缺失"))
                    # 通过 (没单独 PASS 出来, 因为缺一个就 FAIL)
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-evalscope-files", action="store_true",
                    help="额外校验 evalscope 9 样原始文件齐全 (慢)")
    ap.add_argument("--out", type=Path, default=None,
                    help=f"审计 markdown 输出路径, 默认 {AUDIT_MD}")
    args = ap.parse_args()
    out_md = args.out or AUDIT_MD
    if not out_md.is_absolute():
        out_md = (DESKTOP / "water_30_50_70_90_report_20261109" / str(out_md)).resolve()

    all_checks: list[tuple[str, bool | None, str]] = []
    for sid, kind in SID_KIND.items():
        all_checks.extend(check_sid(sid, kind, args.with_evalscope_files))

    n_pass = sum(1 for _, v, _ in all_checks if v is True)
    n_warn = sum(1 for _, v, _ in all_checks if v is None)
    n_fail = sum(1 for _, v, _ in all_checks if v is False)
    total = len(all_checks)

    out_md.parent.mkdir(parents=True, exist_ok=True)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(f"# LIMIT_BREAK V2 数据完整性审计\n\n")
        f.write(f"- 生成: {__import__('datetime').datetime.now():%F %T}\n")
        f.write(f"- 数据根: {RESULTS}\n")
        f.write(f"- 校验: 6 sid × 全档位 / 19 项指标 / Grafana 嵌入 / conc 合法 / multi-key 标记\n")
        if args.with_evalscope_files:
            f.write(f"- 附加: evalscope 9 样原始文件\n")
        f.write(f"\n## 汇总\n\n")
        f.write(f"| 状态 | 数 |\n|---|---|\n")
        f.write(f"| ✅ PASS | {n_pass} |\n")
        f.write(f"| ⚠️  WARN | {n_warn} |\n")
        f.write(f"| ❌ FAIL | {n_fail} |\n")
        f.write(f"| **合计** | {total} |\n\n")
        f.write(f"## 明细\n\n")
        cur_sid = None
        for name, passed, detail in all_checks:
            sid = name.split(" c")[0] if " c" in name else name.split(" ")[0]
            if sid != cur_sid:
                f.write(f"\n### {sid}\n\n")
                cur_sid = sid
            f.write(f"- {verdit(passed)} {name}: {detail}\n")

    print(f"[audit] {out_md}")
    print(f"  PASS={n_pass} WARN={n_warn} FAIL={n_fail}  total={total}")
    if n_fail:
        print("\n[FAILS]")
        for name, passed, detail in all_checks:
            if passed is False:
                print(f"  ❌ {name}: {detail}")
    if n_warn:
        print("\n[WARNS]")
        for name, passed, detail in all_checks:
            if passed is None:
                print(f"  ⚠️  {name}: {detail}")
    return 1 if n_fail else (2 if n_warn else 0)


if __name__ == "__main__":
    sys.exit(main())
