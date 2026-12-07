# -*- coding: utf-8 -*-
"""把 11-02 夜间 shell 直跑的压测结果回填进平台 perf_runs 表。
用法:
  .venv python backfill_runs.py --dry-run   # 只打印将插入的记录,不落库
  .venv python backfill_runs.py             # 正式回填
数据源:
  - 场景配置/阈值: perf_scenarios 表(PR-1 项目)
  - 运行产物: PR-1/PS-xxx/outputs/PS-xxx/parallel_*/benchmark_summary.json + benchmark_percentile.json
  - 起止时间: PR-1/run_manifest_20261102.txt 的 START/END 行
"""
import argparse
import asyncio
import glob
import json
import os
import re
import uuid
from datetime import datetime

import asyncpg

PROJECT_IDENTIFIER = "PR-1"
PR1 = os.path.dirname(os.path.abspath(__file__)) + "\\PR-1"
MANIFEST = os.path.join(PR1, "run_manifest_20261102.txt")
ENV_PATH = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\.env"

# 这次 shell 直跑的场景(manifest 队列顺序;已含 PS-035 尾巴)
SCENES = ["PS-010", "PS-005", "PS-014", "PS-028", "PS-007", "PS-030", "PS-032",
          "PS-006", "PS-015", "PS-029", "PS-002", "PS-008", "PS-017", "PS-025",
          "PS-031", "PS-033", "PS-034", "PS-035"]

# PS-035 等平台还没有的场景:回填前先补场景记录(镜像 PS-034,模型改 deepseek)
NEW_SCENARIOS = {
    "PS-035": {
        "name": "deepseek产能水位验证(30/70/90%峰值×30min)",
        "mirror": "PS-034",  # 以 PS-034 为模板克隆 config/user/folder
        "model": "deepseek-v4.1-flash",
        "parallel": 38,
    },
    "PS-036": {"name": "kimi-k3产能水位验证-70%档", "mirror": "PS-033", "model": "kimi-k3", "parallel": 123},
    "PS-037": {"name": "kimi-k3产能水位验证-90%档", "mirror": "PS-033", "model": "kimi-k3", "parallel": 158},
    "PS-038": {"name": "GLM-5.3产能水位验证-70%档", "mirror": "PS-034", "model": "glm-5.3", "parallel": 202},
    "PS-039": {"name": "GLM-5.3产能水位验证-90%档", "mirror": "PS-034", "model": "glm-5.3", "parallel": 259},
    "PS-040": {"name": "deepseek产能水位验证-70%档", "mirror": "PS-035", "model": "deepseek-v4.1-flash", "parallel": 90},
    "PS-041": {"name": "deepseek产能水位验证-90%档", "mirror": "PS-035", "model": "deepseek-v4.1-flash", "parallel": 115},
}


def load_env():
    env = {}
    for line in open(ENV_PATH, encoding="utf-8"):
        m = re.match(r"^([A-Z_]+)=(.*)$", line.strip())
        if m:
            env[m.group(1)] = m.group(2)
    return env


def jb(v):
    """asyncpg 未注册 codec 时 JSONB 返回 str,统一归一化为 python 对象"""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return None
    return v


def parse_manifest_times(path=None):
    """scene -> (started_at, finished_at, exit_code) 北京时间"""
    started, done = {}, {}
    for line in open(path or MANIFEST, encoding="utf-8", errors="replace"):
        m = re.match(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] (START|END) (PS-\d+)(?: exit=(\d+))?", line)
        if not m:
            continue
        ts, op, scene, code = m.group(1), m.group(2), m.group(3), m.group(4)
        dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        if op == "START":
            started[scene] = dt  # 取最后一次配对(首队列为代理失败批次,末次才是真实运行)
        else:
            done[scene] = (dt, int(code or 0))
    out = {}
    for s, st in started.items():
        if s in done:
            out[s] = (st, done[s][0], done[s][1])
    return out


def map_metrics(summary: dict, pct_rows: list) -> dict:
    def pct_row(label):
        for r in pct_rows:
            if r.get("Percentiles") == label:
                return r
        return {}

    m = summary
    total = int(m.get("Total Requests") or 0)
    ok_n = int(m.get("Success Requests") or 0)
    failed_n = int(m.get("Failed Requests") or 0)
    r_min, r_max, r50, r90, r95, r99 = (pct_row(x) for x in ("min", "max", "50%", "90%", "95%", "99%"))

    def ms_s(v):
        return None if v is None else round(float(v) * 1000, 2)

    return {
        "total_requests": total,
        "success": ok_n,
        "failed": failed_n,
        "error_rate": round(failed_n * 100 / total, 2) if total else 0.0,
        "rps": m.get("Req Throughput (req/s)"),
        "avg_ms": ms_s(m.get("Avg Latency (s)")),
        "min_ms": ms_s(r_min.get("Latency (s)")),
        "p50_ms": ms_s(r50.get("Latency (s)")),
        "p95_ms": ms_s(r95.get("Latency (s)")),
        "p99_ms": ms_s(r99.get("Latency (s)")),
        "max_ms": ms_s(r_max.get("Latency (s)")),
        "errors_by_type": ({"request_failed": failed_n} if failed_n > 0 and ok_n == 0 else {}),
        "sampled": False,
        "ttft_avg_ms": m.get("Avg TTFT (ms)"),
        "ttft_p95_ms": r95.get("TTFT (ms)"),
        "ttft_p90_ms": r90.get("TTFT (ms)"),
        "ttft_p99_ms": r99.get("TTFT (ms)"),
        "tokens_per_sec_avg": m.get("Output Throughput (tok/s)"),
        "tpot_avg_ms": m.get("Avg TPOT (ms)"),
        "itl_avg_ms": m.get("Avg ITL (ms)"),
        "total_throughput_tok_s": m.get("Total Throughput (tok/s)"),
        "kv_cache_hit_rate_pct": m.get("KV Cache Hit Rate (%)"),
        "input_tokens_total": round((m.get("Avg Input Tokens") or 0) * total),
        "output_tokens_total": round((m.get("Avg Output Tokens") or 0) * total),
        "completion_tokens_total": round((m.get("Avg Output Tokens") or 0) * total),
        "cached_tokens_total": 0,
        "engine": "evalscope",
    }


def check_thresholds(thresholds: dict | None, metrics: dict) -> list:
    reasons = []
    if not thresholds:
        return reasons
    rules = [
        ("p95_ms_max", "p95_ms", "P95 时延 {m}ms 超过阈值 {t}ms", lambda m, t: m is not None and m > t),
        ("error_rate_max", "error_rate", "错误率 {m}% 超过阈值 {t}%", lambda m, t: m is not None and m > t),
        ("rps_min", "rps", "吞吐 {m} req/s 低于阈值 {t}", lambda m, t: m is not None and m < t),
        ("ttft_ms_max", "ttft_avg_ms", "平均首 token 时延 {m}ms 超过阈值 {t}ms", lambda m, t: m is not None and m > t),
        ("tokens_per_sec_min", "tokens_per_sec_avg", "平均生成速率 {m} tok/s 低于阈值 {t}", lambda m, t: m is not None and m < t),
    ]
    for tkey, mkey, fmt, violated in rules:
        t = thresholds.get(tkey)
        if t in (None, ""):
            continue
        try:
            t = float(t)
        except (TypeError, ValueError):
            continue
        mo = metrics.get(mkey)
        if violated(mo, t):
            reasons.append(fmt.format(m=mo, t=t))
    return reasons


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--scenes", nargs="*", default=None, help="只回填指定场景,并改用对应 manifest")
    ap.add_argument("--manifest", default=None, help="覆盖默认 manifest 路径")
    args = ap.parse_args()

    env = load_env()
    conn = await asyncpg.connect(
        host=env["POSTGRES_HOST"], port=int(env["POSTGRES_PORT"]),
        user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"],
        database=env["POSTGRES_DB"])
    try:
        proj = await conn.fetchrow("select id from projects where identifier=$1", PROJECT_IDENTIFIER)
        assert proj, "项目 PR-1 不存在"
        project_id = proj["id"]

        sc_rows = await conn.fetch(
            "select id, identifier, name, config, thresholds, user_id, folder_id, sort_order "
            "from perf_scenarios where project_id=$1", project_id)
        scenarios = {}
        for r in sc_rows:
            d = dict(r)
            d["config"] = jb(d.get("config")) or {}
            d["thresholds"] = jb(d.get("thresholds"))
            scenarios[d["identifier"]] = d

        # 补建缺失场景(如 PS-035)
        for ident, spec in NEW_SCENARIOS.items():
            if ident not in scenarios:
                tpl = scenarios[spec["mirror"]]
                cfg = dict(tpl["config"] or {})
                cfg["model"] = spec["model"]
                cfg["parallel"] = spec["parallel"]
                new_id = uuid.uuid4()
                print(f"[{'dry' if args.dry_run else 'insert'}] 新场景 {ident} {spec['name']} (镜像 {spec['mirror']})")
                if not args.dry_run:
                    await conn.execute(
                        "insert into perf_scenarios (id, project_id, user_id, identifier, name, category, "
                        "description, config, thresholds, script_path, folder_id, sort_order, created_at, updated_at) "
                        "values ($1,$2,$3,$4,$5,'llm',null,$6,$7,$8,$9,$10, now(), now())",
                        new_id, project_id, tpl["user_id"], ident, spec["name"],
                        json.dumps(cfg, ensure_ascii=False),
                        json.dumps(tpl["thresholds"]) if tpl["thresholds"] else None,
                        tpl.get("script_path") and re.sub(r"PS-\d+", ident, str(tpl["script_path"])),
                        tpl["folder_id"], tpl["sort_order"])
                scenarios[ident] = {"id": new_id, "identifier": ident, "name": spec["name"],
                                    "config": cfg, "thresholds": tpl["thresholds"]}

        # PFR 编号起点
        max_n = 0
        for ident in await conn.fetch("select identifier from perf_runs where project_id=$1", project_id):
            m = re.match(r"^PFR-(\d+)$", ident["identifier"] or "")
            if m:
                max_n = max(max_n, int(m.group(1)))
        next_n = max_n + 1

        times = parse_manifest_times(args.manifest)
        scenes = args.scenes if args.scenes else SCENES
        print(f"manifest 解析到 {len(times)} 个场景时间窗,{len(scenes)} 个待回填, 现有最大 PFR={max_n}")
        report_sample = await conn.fetchrow(
            "select report_path from perf_runs where project_id=$1 and category='llm' "
            "and report_path is not null order by created_at desc limit 1", project_id)
        print("平台既有 report_path 示例:", report_sample["report_path"] if report_sample else "(无)")

        for scene in scenes:
            if scene not in times:
                print(f"[skip] {scene}: manifest 无完整 START/END")
                continue
            st, fi, exit_code = times[scene]
            summ = glob.glob(os.path.join(PR1, scene, "outputs", scene, "parallel_*/benchmark_summary.json"))
            pctf = glob.glob(os.path.join(PR1, scene, "outputs", scene, "parallel_*/benchmark_percentile.json"))
            if not summ or not pctf:
                print(f"[skip] {scene}: 无 summary/percentile 产物")
                continue
            summary = json.load(open(summ[0], encoding="utf-8"))
            pct_rows = json.load(open(pctf[0], encoding="utf-8"))
            metrics = map_metrics(summary, pct_rows)
            sc = scenarios.get(scene)
            assert sc, f"场景 {scene} 未在库中"
            reasons = check_thresholds(sc["thresholds"], metrics)
            status = "failed" if reasons else "completed"

            cfg_snapshot = dict(sc["config"] or {})
            if "api_key" in cfg_snapshot:
                cfg_snapshot["api_key"] = "***"
            cfg_snapshot["thresholds"] = sc["thresholds"] or {}
            cfg_snapshot["backfilled_from_shell_run"] = True

            ident = f"PFR-{next_n:03d}"
            next_n += 1
            html = os.path.join(PR1, scene, "outputs", scene, "perf_report.html")
            report_path = (f"{PROJECT_IDENTIFIER}/{scene}/outputs/{scene}/perf_report.html"
                           if os.path.exists(html) else None)
            name = f"{sc['name']} · {st.strftime('%m-%d %H:%M:%S')}"
            dur_ms = int((fi - st).total_seconds() * 1000)

            print(f"[{'dry' if args.dry_run else 'insert'}] {ident} <- {scene} {name} status={status} "
                  f"errs={len(reasons)} rps={metrics['rps']:.1f} p95={metrics['p95_ms']}ms "
                  f"err_rate={metrics['error_rate']}% report={bool(report_path)}")
            for r in reasons:
                print(f"    阈值违反: {r}")
            if not args.dry_run:
                await conn.execute(
                    "insert into perf_runs (id, project_id, scenario_id, identifier, name, category, status, "
                    "config, metrics, failure_reasons, error_message, duration_ms, report_path, "
                    "started_at, finished_at, created_at, updated_at) "
                    "values ($1,$2,$3,$4,$5,'llm',$6,$7,$8,$9,null,$10,$11,$12,$13, now(), now())",
                    uuid.uuid4(), project_id, sc["id"], ident, name, status,
                    json.dumps(cfg_snapshot, ensure_ascii=False),
                    json.dumps(metrics, ensure_ascii=False),
                    json.dumps(reasons, ensure_ascii=False) if reasons else None,
                    dur_ms, report_path, st.astimezone(), fi.astimezone())
        print("完成" if not args.dry_run else "(dry-run, 未落库)")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
