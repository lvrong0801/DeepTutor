"""Three-model capacity evidence report; candidates and certified choices remain separate."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import capacity_scan_policy as policy

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "sweep"))
from prod_metrics_19 import SPEC, _fmt, from_agent, from_evalscope
from capacity_scan_controller import source_result


def metrics_table(plan, rows):
    results = []
    for row in rows:
        source = source_result(plan, row["concurrency"], row.get("attempt", 0))
        data = dict(json.loads(source.read_text(encoding="utf-8")), use_steady=True)
        values = from_agent(data) if plan["form"] == "agent" else from_evalscope(data)
        results.append((f"c{row['concurrency']}（复验）" if row.get("attempt") else f"c{row['concurrency']}", values))
    lines = ["<div class='scroll'><table><tr><th>指标</th><th>单位</th>",
             *[f"<th>{html.escape(name)}</th>" for name, _ in results], "</tr>"]
    for index, (name, unit, digits) in enumerate(SPEC):
        lines.append(f"<tr><th>{html.escape(name)}</th><td>{unit or ''}</td>")
        for _, values in results:
            lines.append(f"<td>{html.escape(_fmt(values[index], unit, digits))}</td>")
        lines.append("</tr>")
    return "".join(lines) + "</table></div>"


def conc_value(value):
    if not value:
        return "未认证"
    return "c" + str(value["concurrency"]) if isinstance(value, dict) else "c" + str(value)


def create_report(plan, state):
    if policy.validate_plan(plan):
        raise RuntimeError("report requires the new three-model scan plan contract")
    rows = state["observations"]
    summary = policy.summary(plan, rows, state.get("decision"))
    outcome = {
        "running": "寻峰进行中；尚未证明达到产能极限",
        "capacity_plateau": ("相邻有效档原始总 TPM 平台闭合；Goodput 独立认证"
                            if state.get("decision", {}).get("track") == "raw_total_tpm"
                            else "相邻有效档 Goodput 平台公式闭合"),
        "slo_wall": "首个证据合格的完整档位越过 SLO，停止继续升档；此前通过档保留为 SLO 合格产能参考",
        "service_fault": "一次同档复验后仍受阻；未证明模型产能极限",
        "gateway_admin_limit": "管理/配额限制；不是模型产能墙",
        "stream_integrity_error": "流完整性异常；不是模型产能墙",
        "hold_diagnose": "异常待诊断，尚未签发或尚未闭合复验",
        "observation_low_confidence": "样本/缓存证据不足，只保留观测，不能升档或认证",
    }.get(state.get("stage"), "寻峰未完成")
    evidence = lambda text: html.escape(json.dumps(text, ensure_ascii=False))
    cards = (f"<div class='cards'><div><b>状态</b><strong>{html.escape(outcome)}</strong></div>"
             f"<div><b>原始总 TPM 峰值（候选 → 认证）</b><strong>{conc_value(summary.get('C_raw_total_tpm_candidate'))} → {conc_value(summary.get('C_raw_total_tpm'))}</strong></div>"
             f"<div><b>SLO Goodput（候选 → 认证）</b><strong>{conc_value(summary['C_best_tput_candidate'])} → {conc_value(summary['C_best_tput'])}</strong></div>"
             f"<div><b>C_max_safe（候选 → 认证）</b><strong>{conc_value(summary['C_max_safe_candidate'])} → {conc_value(summary['C_max_safe'])}</strong></div>"
             f"<div><b>C_knee</b><strong>{conc_value(summary['C_knee'])}</strong></div></div>")
    unit = "合格完整任务/分钟" if plan["form"] == "agent" else "合格输入+输出 token/秒"
    parts = ["<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>",
             f"<title>{html.escape(plan['model'])} 寻峰证据</title><style>body{{max-width:1380px;margin:24px auto;padding:0 20px;font-family:'Microsoft YaHei',sans-serif;background:#f5f7fa;color:#172a3b}}h1,h2{{color:#174b75}}h2{{margin-top:28px;border-bottom:1px solid #ccd8df;padding-bottom:8px}}.cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}}.cards>div,.evidence{{background:#fff;padding:16px;border-radius:7px;box-shadow:0 1px 4px #ccd5dd}}.cards b{{display:block;font-size:12px;color:#63778a}}.cards strong{{font-size:16px;display:block;margin-top:8px}}table{{border-collapse:collapse;white-space:nowrap;width:100%;font-size:12px;background:white}}td,th{{border:1px solid #dce4eb;padding:7px;text-align:right}}th{{background:#e7f0f7}}td:first-child,th:first-child{{text-align:left}}.note{{padding:16px;border-left:4px solid #be7b2a;background:#fff9ec;margin:14px 0}}code{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px;color:#66352b}}.small{{color:#657688;font-size:12px}}@media(max-width:800px){{.cards{{grid-template-columns:1fr 1fr}}}}</style></head><body>",
             f"<h1>{html.escape(plan['model'])} · 本轮极限寻峰及异常证据</h1><div class='small'>form={html.escape(plan['form'])} · 仅使用本轮隔离结果根与一次性复验根 · 无旧数据拼接 · Goodput 单位={unit}</div>",
             cards, "<h2>生产客户端 19 项指标</h2>", metrics_table(plan, rows),
             "<h2>逐档资格与三种并发</h2><table><tr><th>档/尝试</th><th>请求</th><th>错误</th><th>Goodput</th><th>input_tpm</th><th>output_tpm</th><th>total_tpm</th><th>goodput_total_tpm</th><th>non_cached_input_tpm</th><th>决策资格</th><th>资格缺口</th><th>缓存实测</th><th>资源归属</th></tr>"]
    for row in rows:
        cache = row["cache"]
        verified_resource = (row.get("service_evidence") or {}).get("independent_model_resources_observed") is True
        observed_tpm = [row.get(key, '-') for key in ('input_tpm', 'output_tpm', 'total_tpm',
                                                 'goodput_total_tpm', 'non_cached_input_tpm')]
        parts.append(f"<tr><td>c{row['concurrency']} / {row.get('attempt', 0)}</td><td>{row['requests']}</td><td>{row['errors']}</td><td>{row['goodput']}</td>"
                     + ''.join(f"<td>{value if value is not None else 'unknown'}</td>" for value in observed_tpm)
                     + f"<td>{row['decision_eligible']}</td><td>{html.escape(', '.join(row['decision_gaps']))}</td><td>{html.escape(str(cache.get('status')) + ' / ' + str(cache.get('hit_pct')) + '%')}</td><td>{'独立产能边界已观测' if verified_resource else 'unknown，不得称 safe'}</td></tr>")
        source = source_result(plan, row["concurrency"], row.get("attempt", 0))
        service_evidence = row.get("service_evidence") or {}
        service_path = source.parent / service_evidence["file"] if service_evidence.get("file") else None
        if service_path is not None and service_path.is_file():
            service = json.loads(service_path.read_text(encoding="utf-8"))
            parts.append(f"<tr><td colspan='8'><details class='evidence'><summary>c{row['concurrency']} 原始/复验异常与资源取证</summary>")
            for entry in service["anomaly_log_samples"]:
                parts.append(f"<code>{html.escape(str(entry.get('file')) + ' ' + str(entry.get('text')))}</code><br>")
            parts.append(f"<div class='small'>{evidence(service.get('resource_scope_note'))}；日志样例已脱敏。原审计/SQLite 不修改。</div></details></td></tr>")
    parts += ["</table>", f"<div class='note'><b>本轮判定：</b>{html.escape(state.get('decision', {}).get('reason', '尚无判定'))}<br><b>认证缺口：</b>{evidence(summary['certification_gaps'])}<br>候选值不是交付认证值。没有独立资源归属、缓存实测和相应 SOAK，不得称 C_max_safe；Agent 合成工具上下文不等于真实工具 SLA。</div>",
              f"<div class='small'>策略 {policy.SCHEMA} · 生成 {datetime.now(timezone.utc).isoformat()} · 状态/复验授权/JSON/SQLite/Agent 审计均保留。</div></body></html>"]
    root = Path(plan["outputs_dir"])
    target = root / f"capacity_review_{plan['form']}.html"
    pending = target.with_suffix(".pending")
    pending.write_text("".join(parts), encoding="utf-8")
    pending.replace(target)
    audit = root / f"capacity_review_{plan['form']}.json"
    audit_pending = audit.with_suffix(".pending")
    audit_pending.write_text(json.dumps({"schema": policy.SCHEMA, "model": plan["model"],
        "stage": state["stage"], "decision": state.get("decision"), "summary": summary,
        "result_root": str(root), "observations": rows,
        "plan_sha256": policy.plan_sha256(plan)}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    audit_pending.replace(audit)
    return {"report": str(target), "audit": str(audit), "records": len(rows), "summary": summary,
            "resources": {f"c{row['concurrency']}/a{row.get('attempt', 0)}": row["service_evidence"] for row in rows},
            "no_old_data": True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    state_path = args.state or Path(plan["outputs_dir"]) / policy.STATE_NAME
    state = policy.load_state(plan, state_path)
    print(json.dumps(create_report(plan, state), ensure_ascii=False))


if __name__ == "__main__":
    raise SystemExit(main())
