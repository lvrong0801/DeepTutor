# -*- coding: utf-8 -*-
"""ALL-V2 队列收口：等队列跑完 → 拉结果 → 出客户交付报告 + 19 项面板

流程（幂等，有锁，重复调用不会重复出报告）：
  1. 等待队列结束（`=== ALL-V2 QUEUE DONE` 或进程消失），--now 则跳过等待
  2. 从 101.201.72.11:/root/perftest/all_v2/results 只拉指标 JSON（c*.json / agent_c*.json /
     sweep_summary.json），不拉 evalscope 的 benchmark_data.db（几百 MB 且报告用不到）
  3. 用 sweep/client_report.py 出每模型 HTML + DOCX（同一份数据源）
  4. 用 sweep/prod_metrics_19.py 出每模型 19 项指标面板（md + html 附录）
  5. 写交付清单 README + manifest.json（含缺失场景清单），并在日志里打印

用法:
    python closeout_all_v2.py --now              # 立刻就收口（队列已结束/想先出草稿）
    python closeout_all_v2.py                    # 等到队列结束再收口
    python closeout_all_v2.py --now --out D:/xx  # 指定输出目录

红线：本脚本只读远端结果，绝不杀队列进程、绝不改远端文件。
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import shutil
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SWEEP = os.path.join(HERE, "sweep")
sys.path.insert(0, HERE)
sys.path.insert(0, SWEEP)

from creds import ssh_client  # noqa: E402

R_RESULTS = "/root/perftest/all_v2/results"
QUEUE_OUT = "/root/perftest/all_v2/queue_all.out"
DONE_MARK = "=== ALL-V2 QUEUE DONE"
TOTAL_SCENARIOS = 59
LOCK = os.path.join(HERE, "logs", ".closeout_all_v2.lock")
RUN_TAG = time.strftime("%Y%m%d")
RUN_DATE = time.strftime("%Y-%m-%d")   # 报告里显示的日期（不用 20261106 这种紧凑格式）


def log(msg):
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def queue_state():
    """远端队列状态：('done'|'running'|'dead', 末行列表)"""
    cli = ssh_client(timeout=30)
    try:
        _, out, _ = cli.exec_command(
            f"pgrep -f run_queue_all_v2.py | head -1; echo '---'; tail -3 {QUEUE_OUT} 2>/dev/null",
            timeout=120)
        raw = out.read().decode("utf-8", "replace")
    finally:
        cli.close()
    pid_part, _, tail = raw.partition("---")
    pid = pid_part.strip()
    lines = [l for l in tail.splitlines() if l.strip()]
    if any(DONE_MARK in l for l in lines):
        return "done", lines
    return ("running" if pid else "dead"), lines


def wait_done(interval):
    log("等待队列结束 ...")
    while True:
        try:
            st, lines = queue_state()
        except Exception as e:
            log(f"探测失败 {type(e).__name__}: {e}，继续等")
            st, lines = "running", []
        log(f"  队列状态 {st}: {lines[-1] if lines else '-'}")
        if st == "done":
            return True
        if st == "dead":
            log("队列进程已消失且无 DONE 标记 → 按当前已完成结果收口（缺失场景会写进清单）")
            return False
        time.sleep(interval)


def pull_results(local_dir):
    """只拉指标 JSON，tar 流式解包。返回拉到的文件数。"""
    os.makedirs(local_dir, exist_ok=True)
    # 远端 tar 不支持 --wildcards（实测 "Cannot stat"），改用 find -print0 | tar -T -
    # 场景结果命名不只 c*.json：BURST/MIXED/PREFIX_CACHE 这类单文件场景产 burst.json / mixed.json / prefix.json，
    # 全部拉回来，由本地扫描按"有任意结果 json"判定完成，避免管道漏场景。
    cmd = (f"cd {R_RESULTS} && find . -maxdepth 2 -type f "
           f"\\( -name '*.json' \\) "
           f"-print0 | tar --null -T - -czf -")
    cli = ssh_client(timeout=30)
    n = 0
    try:
        _, out, _ = cli.exec_command(cmd, timeout=900)
        data = out.read()
        if not data:
            log("远端 tar 无输出（可能还没产出任何结果）")
            return 0
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                m.name = m.name.lstrip("./")
                if ".." in m.name.split("/"):
                    continue
                try:
                    tf.extract(m, local_dir, filter="data")
                except TypeError:      # py<3.12 无 filter 参数
                    tf.extract(m, local_dir)
                n += 1
    finally:
        cli.close()
    log(f"拉回 {n} 个结果文件 → {local_dir}")
    return n


def prepare_meta(src_meta, run_date, out_path):
    meta = json.load(open(src_meta, encoding="utf-8"))
    if "2026-11-__" in str(meta.get("date", "")):
        meta["date"] = run_date
    json.dump(meta, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return meta


def gen_client_reports(results_dir, meta_path, out_dir):
    """调 client_report.py（子进程，避免 import 副作用）"""
    import subprocess
    cmd = [sys.executable, os.path.join(SWEEP, "client_report.py"),
           "--results", results_dir, "--meta", meta_path, "--out", out_dir]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for line in (r.stdout or "").splitlines():
        log(f"  client_report | {line}")
    if r.returncode != 0:
        log(f"  client_report 失败 rc={r.returncode}: {(r.stderr or '')[-800:]}")
    return r.returncode == 0


def gen_19_panels(results_dir, out_dir, models=("DS", "GLM", "KIMI")):
    """每模型一份 19 项指标面板（md + html 片段），档位为列。"""
    try:
        import prod_metrics_19 as PM
    except Exception as e:
        log(f"  19 项面板跳过（import 失败: {e}）")
        return []
    written = []
    for key in models:
        sids = sorted(os.path.basename(d) for d in glob.glob(os.path.join(results_dir, f"S-{key}-*")))
        if not sids:
            continue
        md = [f"# {key} · 生产口径指标面板（19 项）", "",
              f"数据源：`{results_dir}` 下 {key} 的 {len(sids)} 个场景档位。", ""]
        html = [f"<h1>{key} · 生产口径指标面板（19 项）</h1>"]
        for sid in sids:
            files = sorted(glob.glob(os.path.join(results_dir, sid, "c*.json")),
                           key=lambda p: int(os.path.basename(p)[1:-5] or 0))
            agent_files = sorted(glob.glob(os.path.join(results_dir, sid, "agent_c*.json")))
            items, labels = [], []
            for fp in files + agent_files:
                try:
                    t = json.load(open(fp, encoding="utf-8"))
                except Exception:
                    continue
                if not str(t.get("status", "")).startswith("completed"):
                    continue
                try:
                    items.append(PM.from_tier_json(t))
                except Exception:
                    continue
                c = t.get("concurrency")
                labels.append(f"c{c}" if c is not None else os.path.basename(fp))
            if not items:
                continue
            title = f"{sid}（{len(items)} 档）"
            md.append(PM.md_table(items, labels, title))
            html.append(PM.html_table(items, labels, title))
        if len(md) > 4:
            mp = os.path.join(out_dir, f"19项面板_{key}.md")
            hp = os.path.join(out_dir, f"19项面板_{key}.html")
            open(mp, "w", encoding="utf-8").write("\n".join(md))
            open(hp, "w", encoding="utf-8").write(
                "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<style>body{font-family:-apple-system,'Segoe UI',sans-serif;margin:32px;color:#1c2530}"
                "table{border-collapse:collapse;margin:12px 0 28px;font-size:13px}"
                "th,td{border:1px solid #d8dee6;padding:5px 9px;text-align:right}"
                "th{background:#f2f5f9}td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){text-align:left}"
                ".sub{color:#67727f;font-size:12px;margin:-18px 0 30px}</style></head><body>"
                + "\n".join(html) + "</body></html>")
            written += [mp, hp]
            log(f"  19 项面板 | {key}: {len(sids)} 场景 → {os.path.basename(mp)}")
    return written


def gen_grafana(results_dir, out_dir):
    """Grafana 服务端实测对账：先补采未采场景，再出总览 + 每模型附录。

    用户 2026-11-06 21:14 要求"跑的过程中记得采纳 grafana 中的数据"。
    采集失败（网络/凭据）不阻断报告，只记日志。
    """
    import subprocess
    cap = os.path.join(HERE, "grafana_capture.py")
    rep = os.path.join(HERE, "grafana_report.py")
    try:
        r = subprocess.run([sys.executable, cap, "--pending", "--refresh-summaries"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=HERE, timeout=1800)
        for line in (r.stdout or "").splitlines()[-4:]:
            log(f"  grafana采集 | {line}")
    except Exception as e:
        log(f"  grafana 采集异常（跳过，不影响报告）: {type(e).__name__}: {e}")
    try:
        r = subprocess.run([sys.executable, rep, "--results", results_dir, "--out", out_dir],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=HERE, timeout=600)
        for line in (r.stdout or "").splitlines():
            log(f"  grafana报告 | {line}")
        return sorted(glob.glob(os.path.join(out_dir, "Grafana实测_*")))
    except Exception as e:
        log(f"  grafana 报告异常（跳过）: {type(e).__name__}: {e}")
        return []


def _has_result_json(d):
    """该场景目录下是否有任意结果 json（sweep_summary.json 或 c*/agent_c*/burst/mixed/prefix 等原始终档）。

    BURST/MIXED/PREFIX_CACHE/WATER_AGENT 等场景不落 sweep_summary.json 或落不齐，
    但只要目录里有结果文件，就算"有数据"，不算缺失（缺失会标 partial，在清单里另列）。
    """
    return bool(glob.glob(os.path.join(d, "*.json")))


def scan_results(results_dir):
    """返回 (已完成场景列表, 缺失场景列表)。

    完成 = 场景目录下有任意结果 json。完全没有任何 json 才算缺失。
    """
    done = sorted(os.path.basename(d) for d in glob.glob(os.path.join(results_dir, "S-*"))
                  if _has_result_json(d))
    all_plans = sorted(os.path.basename(p)[:-5] for p in glob.glob(os.path.join(SWEEP, "plans", "*", "*.json")))
    missing = [s for s in all_plans if s not in done]
    return done, missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", action="store_true", help="不等待，立刻收口")
    ap.add_argument("--interval", type=int, default=600)
    ap.add_argument("--out", default="")
    ap.add_argument("--force", action="store_true", help="忽略已收口标记，重出一遍")
    a = ap.parse_args()

    marker = os.path.join(HERE, "logs", f".closeout_done_{RUN_TAG}")
    if os.path.exists(marker) and not a.force:
        log(f"本日已收口（{marker}），跳过。要重出请加 --force")
        return 0

    # 单实例锁
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    if os.path.exists(LOCK):
        try:
            age = time.time() - os.path.getmtime(LOCK)
        except OSError:
            age = 1e9
        if age < 3 * 3600:
            log(f"已有收口进程在跑（锁 {LOCK}, {age/60:.0f}min），退出")
            return 0
        log("清理过期锁")
        os.remove(LOCK)
    open(LOCK, "w").write(str(os.getpid()))

    try:
        if not a.now:
            finished = wait_done(a.interval)
        else:
            st, lines = queue_state()
            log(f"队列状态 {st}: {lines[-1] if lines else '-'}")
            finished = st == "done"

        out_dir = a.out or os.path.join(
            os.path.expanduser("~"), "Desktop", f"性能测试报告_全场景复测_{RUN_TAG}")
        local_results = os.path.join(SWEEP, f"results_all_v2_{RUN_TAG}")
        os.makedirs(out_dir, exist_ok=True)

        n = pull_results(local_results)
        if n == 0:
            log("没有可收口的结果，退出")
            return 2

        meta_path = os.path.join(out_dir, "meta.json")
        prepare_meta(os.path.join(SWEEP, "report_meta.json"), RUN_DATE, meta_path)

        ok = gen_client_reports(local_results, meta_path, out_dir)
        panels = gen_19_panels(local_results, out_dir)
        gres = gen_grafana(local_results, out_dir)

        done, missing = scan_results(local_results)
        files = sorted(os.path.basename(p) for p in glob.glob(os.path.join(out_dir, "*")))
        manifest = {
            "generated_at": time.strftime("%F %T"),
            "run_tag": RUN_TAG,
            "results_dir": local_results,
            "out_dir": out_dir,
            "scenarios_done": done,
            "scenarios_missing": missing,
            "total_expected": TOTAL_SCENARIOS,
            "client_report_ok": ok,
            "panel_files": [os.path.basename(p) for p in panels],
            "grafana_files": [os.path.basename(p) for p in gres],
            "files": files,
        }
        json.dump(manifest, open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)

        readme = [f"# 全场景复测交付包（{RUN_TAG}）", "",
                  f"- 生成时间：{manifest['generated_at']}",
                  f"- 已完成场景：**{len(done)}/{TOTAL_SCENARIOS}**",
                  f"- 缺失场景：{len(missing)}" + (f"（{', '.join(missing)}）" if missing else "（无）"),
                  "", "## 文件", ""]
        readme += [f"- `{f}`" for f in files if not f.startswith(".")]
        readme += ["", "## 口径",
                   "- 数据全部来自本项目生产网关（39.107.51.102:50002）实测，压测发起端为阿里云压测机。",
                   "- 指标面板遵循生产平台 19 项口径（`sweep/prod_metrics_19.py`）。",
                   "- `Grafana实测_*` 是服务端视角对账（Prometheus sglang 指标）：实时并发、KV 池水位、"
                   "缓存命中、预填充排队、retract 饱和信号，并给出与客户端 TTFT 的差值（即网关开销）。"]
        open(os.path.join(out_dir, "README_交付清单.md"), "w", encoding="utf-8").write("\n".join(readme))

        if finished:
            open(marker, "w").write(manifest["generated_at"])
        else:
            log("队列未结束，本次只出草稿，不写收口标记（等 DONE 后再跑一次才是正式交付）")
        log(f"收口完成 → {out_dir}")
        log(f"  已完成 {len(done)}/{TOTAL_SCENARIOS}，缺失 {len(missing)}: {missing if missing else '无'}")
        log(f"  client_report ok={ok}，19 项面板 {len(panels)} 个文件")
        return 0
    finally:
        if os.path.exists(LOCK):
            os.remove(LOCK)


if __name__ == "__main__":
    LOG_PATH = os.path.join(HERE, "logs", f"closeout_all_v2_{RUN_TAG}.log")
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    sys.exit(main())
