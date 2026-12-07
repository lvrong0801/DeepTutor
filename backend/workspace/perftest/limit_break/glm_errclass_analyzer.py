"""GLM 错误形态分析器 — 把 retry 跑完的 c{n}.json + evalscope benchmark_data.db
还原成 6 类错误分类, 落盘 c{n}.errclass.json

错误形态 6 分类:
  err_http_4xx      — 4xx (含 401/403/404; 不含 429)
  err_http_429      — 限流
  err_http_5xx      — 网关服务侧故障
  err_conn_rst      — TCP 层失败, 0 字节 (latency=None / no chunk)
  err_empty_stream  — HTTP 200 但 stream 0 chunk (评估已完成但没出 token)
  err_unknown       — 其他

调用入口:
  - night_runner / orchestrator 末尾跑 (远端正跑)
  - 也支持 --remote-sid S-GLM-WATER_DS-RETRY --remote-only 只跑远端分析
"""
from __future__ import annotations
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client, SUDO

R_RESULTS = "/root/perftest/all_v2/results_limit_break"


# 远端 python 脚本: 对指定 sid 的所有 c*.json + evalscope db 做 errclass 分类
REMOTE_ANALYZER = '''
import base64, glob, json, os, pickle, sqlite3, sys
from collections import Counter

BASE = "/root/perftest/all_v2/results_limit_break"
sid = sys.argv[1]
sid_dir = os.path.join(BASE, sid)

def classify_row(success, latency, response_blob):
    """单条样本分类 — 没有 http status, 用启发式
       注意: 完全精确的 http_status 需要 patch tier_runner, 但本次依赖:
         - success=0 + latency=None → conn_rst (连 HTTP 都没握上)
         - success=0 + latency<2s → 大概率 4xx/5xx 立即拒
         - success=0 + latency>=2s → empty_stream (网关挂住但没出 token)
         - success=1 (但未完成) → 实际算 ok 不计入 err
       仅当 response_blob 解出有 error/status 字段再覆盖分类
    """
    if success == 1:
        return None
    # 解 blob 看有没有显式 status
    if response_blob:
        try:
            raw = base64.b64decode(response_blob) if isinstance(response_blob, str) else response_blob
            msgs = pickle.loads(raw)
            if isinstance(msgs, dict):
                st = msgs.get("status") or msgs.get("status_code") or msgs.get("code")
                if st:
                    st = int(st)
                    if st == 429: return "err_http_429"
                    if 400 <= st < 500: return "err_http_4xx"
                    if 500 <= st < 600: return "err_http_5xx"
        except Exception:
            pass
    if latency is None:
        return "err_conn_rst"
    if latency < 2.0:
        return "err_http_unknown_quick_fail"  # 不知道是 4xx 还是 5xx
    return "err_empty_stream"


def analyze_one(cjson_path):
    """分析一个 c{n}.json + 对应 evalscope db"""
    cn = os.path.basename(cjson_path).replace(".json", "")
    with open(cjson_path) as f:
        cj = json.load(f)
    flat = cj.get("flat", {})
    sid = cj.get("sid", "")
    conc = cj.get("concurrency", 0)
    # 找对应 evalscope db (k0 shard 单 key, k0..k4 多 key)
    dbs = glob.glob(os.path.join(sid_dir, "evalscope", f"{sid}-{cn}.k*", "parallel_*", "benchmark_data.db"))
    counter = Counter()
    total_fail = 0
    for db_path in dbs:
        try:
            con = sqlite3.connect(db_path)
            c = con.cursor()
            c.execute("SELECT success, latency, response_messages FROM result")
            for success, latency, blob in c.fetchall():
                cls = classify_row(success, latency, blob)
                if cls:
                    counter[cls] += 1
                    total_fail += 1
            con.close()
        except Exception as e:
            counter[f"db_fail:{os.path.basename(db_path)}"] += 1
    # 落 errclass json
    out = {
        "sid": sid,
        "conc": conc,
        "err_total": total_fail,
        "err_rate_pct": flat.get("error_rate"),
        "rps": flat.get("rps"),
        "ttft_p99_ms": flat.get("ttft_p99_ms"),
        "errclass": dict(counter.most_common()),
        "shards": len(dbs),
    }
    out_fp = cjson_path.replace(".json", ".errclass.json")
    with open(out_fp, "w") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    return out_fp, out


results = []
for cjson_path in sorted(glob.glob(os.path.join(sid_dir, "c*.json"))):
    try:
        fp, out = analyze_one(cjson_path)
        results.append(out)
        print(f"OK {fp}")
    except Exception as e:
        print(f"FAIL {cjson_path}: {e}", file=sys.stderr)
print(json.dumps({"analyzed": len(results), "results": results}, ensure_ascii=False, indent=2))
'''


def run_remote_analyzer(cli, sid: str) -> dict:
    """把 REMOTE_ANALYZER 推到压测机 + 跑"""
    import base64 as b64mod
    b64 = b64mod.b64encode(REMOTE_ANALYZER.encode()).decode()
    cmd1 = f"{SUDO} bash -c 'echo {b64} | base64 -d > /tmp/_glm_errclass_analyzer.py'"
    si, so, se = cli.exec_command(cmd1, timeout=30)
    err = se.read().decode(errors="replace")
    if err:
        raise RuntimeError(f"push analyzer fail: {err}")
    cmd2 = f"{SUDO} /root/perftest/server_bundle_scenarios/.venv/bin/python /tmp/_glm_errclass_analyzer.py {sid}"
    si, so, se = cli.exec_command(cmd2, timeout=180)
    out = so.read().decode(errors="replace")
    err = se.read().decode(errors="replace")
    print(out)
    if err:
        print("STDERR:", err, file=sys.stderr)
    # 抽出最后一行 json
    for line in out.splitlines()[::-1]:
        if line.strip().startswith("{"):
            return json.loads(line)
    raise RuntimeError("no json output from remote analyzer")


def list_retry_sids(cli) -> list[str]:
    """找压测机上所有 -RETRY 结尾的 sid 目录"""
    cmd = f"{SUDO} ls -1d {R_RESULTS}/*-RETRY 2>/dev/null || true"
    si, so, se = cli.exec_command(cmd, timeout=30)
    out = so.read().decode(errors="replace")
    return [Path(p.strip()).name for p in out.splitlines() if p.strip()]


def main() -> int:
    cli = ssh_client()
    # 指定 sid
    if "--remote-sid" in sys.argv:
        sid = sys.argv[sys.argv.index("--remote-sid") + 1]
        sids = [sid]
    else:
        sids = list_retry_sids(cli)
    if not sids:
        print("压测机上没有找到 *-RETRY 目录, 退出")
        return 0
    print(f"分析 {len(sids)} 个 retry sid: {sids}")
    summary = {}
    for sid in sids:
        print(f"\n=== {sid} ===")
        try:
            r = run_remote_analyzer(cli, sid)
            summary[sid] = r
        except Exception as e:
            print(f"FAIL {sid}: {e}", file=sys.stderr)
            summary[sid] = {"error": str(e)}
    # 落本地汇总
    outdir = HERE / "results_retry_local"
    outdir.mkdir(exist_ok=True)
    fp = outdir / f"_glm_errclass_summary_{int(__import__('time').time())}.json"
    fp.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n本地汇总: {fp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
