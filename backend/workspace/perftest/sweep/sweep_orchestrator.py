#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拐点扫荡编排器: 逐档串行发车 + 增量落盘 + 健康探针 + 断点续跑

    python sweep_orchestrator.py <plan.json> [--resume] [--only-step|--only-expand]

plan.json 形如:
{
  "sid": "SWEEP-DS-PROD", "model": "Deepseek-V4.1-Flash",
  "url": "http://.../v1/chat/completions", "api_key": "sk-...",
  "max_tokens": 512, "duration": 100, "read_timeout": 600,
  "prompt": "用三句话解释什么是性能测试",
  "outputs_dir": "/root/perftest/sweep/results",
  "tiers": [16,32,...], "expand": [288,...], "cooldown": 20
}

产物:
  <outputs_dir>/<sid>/c<conc>.json        每档明细(子进程写)
  <outputs_dir>/<sid>/sweep_summary.json  增量汇总(含每档指标 + 阶段标记)
  <outputs_dir>/<sid>/logs/c<conc>.log    每档控制台日志
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

RESULT_PREFIX = "PERF_RESULT_JSON::"
HERE = os.path.dirname(os.path.abspath(__file__))


def _load_slo():
    """懒加载 slo_calculator(agent/ 目录), 远端没推该文件时优雅降级为 None,
    挂判定的档位自动跳过而不影响压测主流程。"""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "agent"))
        import slo_calculator
        return slo_calculator
    except Exception:
        return None


def log(msg):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def probe(plan, timeout=20):
    """单请求健康探针: 返回 (ok, 描述). 用于档间确认 SUT 没被打挂."""
    body = json.dumps({
        "model": plan["model"],
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 4,
        "stream": False,
    }).encode()
    req = urllib.request.Request(plan["url"], data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + (plan.get("api_key")
                                                                        or (plan.get("api_keys") or [""])[0])})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
        return True, f"{(time.time() - t0) * 1000:.0f}ms"
    except Exception as e:
        return False, str(e)[:120]


def wait_healthy(plan, tries=6, gap=10):
    for i in range(tries):
        ok, info = probe(plan)
        if ok:
            return True
        log(f"  health probe failed ({i + 1}/{tries}): {info}")
        time.sleep(gap)
    return False


def parse_tier(stdout):
    last = None
    for line in stdout.splitlines():
        if line.startswith(RESULT_PREFIX):
            last = line[len(RESULT_PREFIX):]
    if not last:
        return None
    try:
        return json.loads(last)
    except Exception:
        return None


def tier_flat(t):
    fl = t.get("flat") or {}
    if fl:
        return fl
    m = t.get("metrics") or {}
    return {
        "rps": m.get("Req Throughput (req/s)"),
        "tok_s": m.get("Output Throughput (tok/s)"),
        "ttft_avg_ms": m.get("Avg TTFT (ms)"),
        "error_rate": round((m.get("Failed Requests") or 0) * 100 / (m.get("Total Requests") or 1), 2),
        "total_requests": m.get("Total Requests"),
    }


def suspect(t, max_rps):
    """可疑档判定: 环境被第三方压测干扰时, 典型表现是错误率突增或吞吐断层式回落"""
    if t.get("status") not in ("completed", "completed_with_warning"):
        return True
    fl = tier_flat(t)
    err = fl.get("error_rate") or 0
    rps = fl.get("rps") or 0
    if err > 5:
        return True
    if max_rps and rps and rps < max_rps * 0.75:
        return True
    return False


def brief(t):
    fl = t.get("flat") or {}
    if fl:
        return (f"c={t.get('concurrency'):>4} rps={fl.get('rps')} ttft={fl.get('ttft_avg_ms')} "
                f"p95={fl.get('p95_ms')} err={fl.get('error_rate')}% tok/s={fl.get('tok_s')}")
    m = t.get("metrics") or {}
    return (f"c={t.get('concurrency'):>4} rps={m.get('Req Throughput (req/s)')} "
            f"ttft={m.get('Avg TTFT (ms)')} "
            f"err={round((m.get('Failed Requests') or 0) * 100 / (m.get('Total Requests') or 1), 2)}% "
            f"tok/s={m.get('Output Throughput (tok/s)')}")


def main():
    plan_path = os.path.abspath(sys.argv[1])
    resume = "--resume" in sys.argv
    only_step = "--only-step" in sys.argv
    only_expand = "--only-expand" in sys.argv
    retry_bad = 1
    if "--retry-bad" in sys.argv:
        try:
            retry_bad = int(sys.argv[sys.argv.index("--retry-bad") + 1])
        except Exception:
            pass
    plan = json.load(open(plan_path, encoding="utf-8"))

    sid = plan["sid"]
    out_dir = os.path.join(plan["outputs_dir"], sid)
    os.makedirs(os.path.join(out_dir, "logs"), exist_ok=True)
    summary_path = os.path.join(out_dir, "sweep_summary.json")

    phases = []
    if not only_expand:
        phases.append(("step", [int(x) for x in plan.get("tiers") or []]))
    if not only_step:
        phases.append(("expand", [int(x) for x in plan.get("expand") or []]))

    summary = {"sid": sid, "model": plan["model"], "display": plan.get("display"),
               "url": plan.get("url"), "max_tokens": plan.get("max_tokens"),
               "duration": plan.get("duration"), "started_at": time.strftime("%F %T"),
               "tiers": [], "phases": [p[0] for p in phases]}
    if resume and os.path.exists(summary_path):
        old = json.load(open(summary_path, encoding="utf-8"))
        summary["tiers"] = old.get("tiers") or []
        summary["started_at"] = old.get("started_at") or summary["started_at"]
    done = {int(t["concurrency"]) for t in summary["tiers"] if t.get("status") == "completed"}

    log(f"=== SWEEP {sid} START (model={plan['model']} max_tokens={plan.get('max_tokens')} "
        f"duration={plan.get('duration')}s, resume={resume}, retry_bad={retry_bad}, done={sorted(done)}) ===")

    # 本组已达成过的最高吞吐, 用于识别"第三方压测抢资源"造成的断层式回落
    max_rps = max([(tier_flat(t).get("rps") or 0) for t in summary["tiers"]
                   if t.get("status") == "completed"] or [0])

    def run_tier(phase, conc):
        # 2026-11-04 多 key 分片: 网关按 key 限并发(单 key 上限), evalscope 单进程
        # 只认一个 api_key。plan 带 api_keys 且档位并发超过单 key 上限
        # (per_key_limit, 未配置则按 keys 数均摊)时, 拆 N 个子进程并发跑、结果合并。
        keys = plan.get("api_keys") or []
        per_lim = int(plan.get("per_key_limit") or 0)
        n_split = 1
        if keys and conc > 1:
            if per_lim:
                n_split = min(len(keys), -(-conc // per_lim))  # ceil
            else:
                n_split = len(keys)
        if n_split <= 1:
            cmd = [sys.executable, os.path.join(HERE, "tier_runner.py"), plan_path, str(conc), phase]
            t0 = time.time()
            try:
                p = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=int(plan.get("duration") or 100) + 900)
                out, err, code = p.stdout, p.stderr, p.returncode
            except subprocess.TimeoutExpired as e:
                out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
                err, code = "subprocess timeout", -9
            wall = round(time.time() - t0, 1)
            return out, err, code, wall

        # 多 key 拆分: 每 key 一个子进程, 并发均摊(前 r 个多 1), TIER_KEY_IDX 绑 key。
        base, r = divmod(conc, n_split)
        parts = [base + (1 if i < r else 0) for i in range(n_split)]
        procs = []
        env = os.environ.copy()
        t0 = time.time()
        log(f"  multi-key split: c={conc} -> {n_split} shards {parts} (per_key_limit={per_lim or 'auto'})")
        for i, pc in enumerate(parts):
            e = dict(env)
            e["TIER_KEY_IDX"] = str(i)
            procs.append((pc, subprocess.Popen(
                [sys.executable, os.path.join(HERE, "tier_runner.py"), plan_path, str(pc), phase],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=e)))
        outs = []  # [(pc, stdout, stderr, rc)] — 必须用列表! 同档分片并发数常相同(如 3×10),
        #  dict 按并发数做键会互相覆盖只剩最后一个分片(2026-11-04 冒烟实测即踩此坑)
        code = 0
        deadline = time.time() + int(plan.get("duration") or 100) + 1200
        for pc, p in procs:
            try:
                o, e2 = p.communicate(timeout=max(60, int(deadline - time.time()))
                                      if time.time() < deadline else 60)
                outs.append((pc, o, e2, p.returncode))
                code = code or p.returncode
            except subprocess.TimeoutExpired:
                p.kill()
                o, e2 = p.communicate()
                outs.append((pc, o, e2, -9))
                code = -9
        wall = round(time.time() - t0, 1)
        # 各 shard 原始输出留档(排查用): logs/c{conc}.key{i}.log
        for i, (pc, o, e2, rc) in enumerate(outs):
            try:
                with open(os.path.join(out_dir, "logs", f"c{conc}.key{i}.log"), "w",
                          encoding="utf-8") as f:
                    f.write(f"# shard conc={pc} rc={rc}\n" + o + "\n--- STDERR ---\n" + (e2 or ""))
            except Exception:
                pass
        # 合并结果: 求和型指标相加, 均值型加权平均, 分位取各分片 max(保守口径)
        merged = None
        ok_parts = []
        for pc, o, e2, rc in outs:
            t = parse_tier(o)
            if t and t.get("status", "").startswith("completed"):
                ok_parts.append(t)
        if ok_parts:
            tot = sum(int((t.get("flat") or {}).get("total_requests") or 0) for t in ok_parts)
            fail = sum(int((t.get("flat") or {}).get("failed_requests") or 0) for t in ok_parts)
            wsum = sum(int((t.get("flat") or {}).get("total_requests") or 0) or 1 for t in ok_parts)

            def wavg(field):
                pairs = []
                for part in ok_parts:
                    fl = part.get("flat") or {}
                    v = fl.get(field)
                    if v is not None:
                        pairs.append((v, int(fl.get("total_requests") or 1)))
                return round(sum(v * w for v, w in pairs) / sum(w for _, w in pairs), 2) if pairs else None

            def smax(field):
                vs = []
                for part in ok_parts:
                    v = (part.get("flat") or {}).get(field)
                    if v is not None:
                        vs.append(v)
                return max(vs) if vs else None

            merged = ok_parts[0]
            merged["concurrency"] = conc
            merged["multi_key"] = {"shards": parts, "ok_shards": len(ok_parts),
                                   "total_shards": len(outs)}
            merged["flat"] = {
                "total_requests": tot,
                "failed_requests": fail,
                "error_rate": round(fail * 100 / tot, 2) if tot else None,
                "rps": round(sum((t.get("flat") or {}).get("rps") or 0 for t in ok_parts), 2),
                "tok_s": round(sum((t.get("flat") or {}).get("tok_s") or 0 for t in ok_parts), 2),
                # 客户报告口径（2026-11-06）: 分片求和型相加，均值型按请求数加权，分位取最大（保守）
                "total_tok_s": round(sum((t.get("flat") or {}).get("total_tok_s") or 0
                                         for t in ok_parts), 2) or None,
                "tpot_avg_ms": wavg("tpot_avg_ms"),
                "itl_avg_ms": wavg("itl_avg_ms"),
                "avg_in_tokens": wavg("avg_in_tokens"),
                "ttft_avg_ms": wavg("ttft_avg_ms"),
                "ttft_p95_ms": smax("ttft_p95_ms"),
                "ttft_p99_ms": smax("ttft_p99_ms"),
                "p95_ms": smax("p95_ms"),
                "p99_ms": smax("p99_ms"),
                "avg_out_tokens": wavg("avg_out_tokens"),
                "test_duration_s": smax("test_duration_s"),
            }
            # 稳态段(2026-11-06): 各分片都带 steady 才合并; 求和型相加、均值型按成功数加权、分位取 max
            st_parts = [t["steady"] for t in ok_parts if isinstance(t.get("steady"), dict)
                        and not t["steady"].get("insufficient_window")]
            if st_parts:
                st_req = sum(int(s.get("requests") or 0) for s in st_parts)
                st_ok = sum(int(s.get("success") or 0) for s in st_parts)
                st_span = max((s.get("window_s") or 0) for s in st_parts) or 1
                st_tok = sum((s.get("tok_s") or 0) for s in st_parts) * st_span

                def st_wavg(field, weight="success"):
                    pairs = [(s.get(field), int(s.get(weight) or 1)) for s in st_parts
                             if s.get(field) is not None]
                    return round(sum(v * w for v, w in pairs) / sum(w for _, w in pairs), 2) if pairs else None

                def st_max(field):
                    vs = [s.get(field) for s in st_parts if s.get(field) is not None]
                    return max(vs) if vs else None

                merged["steady"] = {
                    "window_s": round(st_span, 1),
                    "discard_s": st_parts[0].get("discard_s"),
                    "requests": st_req,
                    "success": st_ok,
                    "error_rate": round((st_req - st_ok) * 100 / st_req, 2) if st_req else None,
                    "rps": round(st_req / st_span, 2),
                    "tok_s": round(st_tok / st_span, 1),
                    "ttft_avg_ms": st_wavg("ttft_avg_ms"),
                    "ttft_p95_ms": st_max("ttft_p95_ms"),
                    "ttft_p99_ms": st_max("ttft_p99_ms"),
                    "lat_p95_ms": st_max("lat_p95_ms"),
                    "tpot_avg_ms": st_wavg("tpot_avg_ms"),
                }
                for k in ("error_rate", "rps", "tok_s", "ttft_avg_ms", "ttft_p95_ms", "lat_p95_ms"):
                    merged["flat"]["steady_" + k] = merged["steady"].get(k)
                merged["flat"]["steady_window_s"] = merged["steady"]["window_s"]
                merged["flat"]["steady_discard_s"] = merged["steady"]["discard_s"]
        out_lines = [f"[orchestrator] merged {len(ok_parts)}/{len(outs)} shards"]
        if merged:
            out_lines.append(RESULT_PREFIX + json.dumps(merged, ensure_ascii=False))
        out = "\n".join(out_lines)
        return out, "multi-key mode", code, wall

    deferred = False
    for phase, tiers in phases:
        if deferred:
            break
        for conc in tiers:
            if conc in done:
                log(f"skip c={conc} (already completed)")
                continue
            if not wait_healthy(plan):
                # 服务端 5xx/503: 说明此刻有别的压测在抢资源, 换模型跑, 稍后回来补
                log(f"!!! SUT unhealthy before c={conc}, DEFER this model (switch to next model)")
                summary["deferred"] = f"unhealthy before c={conc}"
                deferred = True
                break

            attempt = 0
            while True:
                attempt += 1
                log(f"START {phase} c={conc}" + (f" (retry {attempt - 1})" if attempt > 1 else ""))
                out, err, code, wall = run_tier(phase, conc)
                with open(os.path.join(out_dir, "logs", f"c{conc}.log"), "w", encoding="utf-8") as f:
                    f.write(out + "\n--- STDERR ---\n" + (err or ""))

                t = parse_tier(out)
                if not t:
                    t = {"concurrency": conc, "status": "failed", "error": (err or out)[-1500:], "wall_s": wall}
                t.setdefault("phase", phase)
                t["wall_s_total"] = wall
                if code != 0 and t.get("status") == "completed":
                    t["status"] = "completed_with_warning"

                bad = suspect(t, max_rps)
                if bad and attempt <= retry_bad:
                    log(f"SUSPECT c={conc} -> {brief(t)} ; 冷却后重测")
                    time.sleep(15)
                    continue
                if bad:
                    t["suspect"] = True
                    log(f"BAD    c={conc} 重测后仍异常, 保留数据并打标(可能为真实饱和或持续外部干扰)")
                break

            summary["tiers"] = [x for x in summary["tiers"] if int(x["concurrency"]) != conc] + [t]
            summary["tiers"].sort(key=lambda x: (x.get("phase", ""), int(x["concurrency"])))
            with open(summary_path, "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=1)

            # ── 2026-11-05 长文本/Agent 形态 SLO 判定挂载 ─────────────────
            # plan 带 ttft_baseline_ms 才启用漂移判; 带 kv_hit_drop_threshold 才启用 KV 判。
            # 两个判定都只影响打标/status, 不影响压测主流程(已跑完的档位数据保留)。
            slo = _load_slo()
            if slo and t.get("status", "").startswith("completed"):
                if plan.get("ttft_baseline_ms"):
                    try:
                        drift = slo.judge_ttft_drift(
                            t, plan["ttft_baseline_ms"],
                            threshold=float(plan.get("ttft_drift_threshold", 1.5)))
                        t.setdefault("slo", {})["ttft_drift"] = drift
                        if drift.get("status") == "fail":
                            t["status"] = "completed_with_warning"
                            t["slo_flag"] = "ttft_drift"
                    except Exception as e:
                        log(f"  [slo] ttft drift 判定异常(不打标): {e}")
                if plan.get("kv_hit_drop_threshold"):
                    try:
                        kv = slo.judge_kv_stability(
                            t, drop_threshold=float(plan["kv_hit_drop_threshold"]))
                        t.setdefault("slo", {})["kv_stability"] = kv
                        if kv.get("status") == "fail":
                            t["status"] = "completed_with_warning"
                            t["slo_flag"] = (t.get("slo_flag") or "") + "|kv_unstable"
                    except Exception as e:
                        log(f"  [slo] kv stability 判定异常(不打标): {e}")
                # 判定结果落盘(更新过的 status 再写一次)
                with open(summary_path, "w", encoding="utf-8") as f:
                    json.dump(summary, f, ensure_ascii=False, indent=1)

            if t.get("status", "").startswith("completed"):
                log(f"END   {phase} c={conc} in {wall}s -> {brief(t)}")
            else:
                log(f"FAIL  {phase} c={conc} in {wall}s err={(t.get('error') or '')[:200]}")

            rps_now = tier_flat(t).get("rps") or 0
            if rps_now and not t.get("suspect"):
                max_rps = max(max_rps, rps_now)

            cd = int(plan.get("cooldown") or 20)
            if cd:
                time.sleep(cd)
            # 档间静置期: 等待服务端上一档队列排空 / 限流计数衰减，下一档不再继承上一档的"堆积"。
            # 应对 GLM-5.3 在 352/384/416 并发档的限流自激问题（2026-11-04 排查后策略）。
            pcd = int(plan.get("post_tier_cooldown") or 0)
            if pcd > 0:
                log(f"  post-tier cooldown {pcd}s（静置排空服务端队列后再开始下一档）")
                time.sleep(pcd)

    summary["finished_at"] = time.strftime("%F %T")
    if deferred:
        summary["deferred"] = True
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    if deferred:
        log(f"=== SWEEP {sid} DEFERRED ({len(summary['tiers'])} tiers done) -> {summary_path} ===")
        sys.exit(42)
    log(f"=== SWEEP {sid} DONE ({len(summary['tiers'])} tiers) -> {summary_path} ===")


if __name__ == "__main__":
    main()
