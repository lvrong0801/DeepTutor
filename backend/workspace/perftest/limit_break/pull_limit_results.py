"""limit_break 结果拉回 — sftp get + evalscope 原始数据【全量】拉回本地冷备

用法:
  .venv/Scripts/python.exe pull_limit_results.py               # 只拉浓缩件(c*.json/agent_c*.json)
  .venv/Scripts/python.exe pull_limit_results.py --evalscope   # 浓缩件 + evalscope 全量原始数据 (钦定)
  .venv/Scripts/python.exe pull_limit_results.py --dry-run     # 只列要拉哪些, 不动手

2026-11-09 钦定: evalscope 跑出来的【所有】原始数据都必须保留 —— 不只是 benchmark_data.db,
还包括:
  benchmark_args.json       原始命令行/采样参数
  benchmark_summary.json    与浓缩件同源的汇总快照
  benchmark_percentile.json P50/P90/P95/P99 逐 token 分位
  benchmark_data.db         per-request 明细表 (关键)
  workload_throughput.json  时间窗口吞吐曲线
  workload_timeline.json    请求时间线
  benchmark.log             evalscope CLI 输出 (含 stats_report / 错误堆栈)
  perf_report.html          evalscope 原生可视化报告 (唯一档级 HTML)

产物路径:
  limits/results_limit_break/S-*/c*.json / agent_c*.json                浓缩件
  limits/results_limit_break/S-*/evalscope/<shard>/<task>/...            全量原始 (平行目录结构)
  limits/LOG_LIMIT_RUN.md (台账追加)
"""
import sys
import os
import json
from pathlib import Path
from datetime import datetime

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client, SUDO   # noqa: E402

REMOTE = os.environ.get("LIMIT_RESULTS_ROOT", "/root/perftest/all_v2/results_limit_break_20261117")
LOCAL = HERE / "results_limit_break_20261117"
DRY_RUN = "--dry-run" in sys.argv
WITH_EVAL = "--evalscope" in sys.argv

PLAN_SIDS = [
    "S-DS-WATER_DS-LIMIT", "S-DS-WATER_AGENT-LIMIT",
    "S-KIMI_PRO-WATER_DS-LIMIT", "S-KIMI_PRO-WATER_AGENT-LIMIT",
    "S-KIMI-WATER_DS-LIMIT", "S-KIMI-WATER_AGENT-LIMIT",
]


def list_remote(cli, path):
    """jstoken 没法 SFTP 读 /root, 用 sudo ls 拿文件名列表."""
    _, out, _ = cli.exec_command(f"{SUDO} ls -1 {path} 2>/dev/null || true", timeout=20)
    return [x for x in out.read().decode().splitlines() if x.strip()]


def fetch_remote_file(cli, remote_path: str, local_path: Path) -> bool:
    """sudo cat 拉文件; 二进制也能传 (paramiko 自动 base64-safe 通过 channel).
    注意: 大文件 (>50MB) 可能慢, 但 benchmark_data.db ~MB 级, 走得动."""
    try:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        _, out, err = cli.exec_command(f"{SUDO} cat -- {remote_path}", timeout=120, bufsize=1024*1024)
        chan = out.channel
        # 二进制安全: 用 chan 读 raw bytes
        chan.settimeout(120)
        buf = bytearray()
        while True:
            chunk = chan.recv(64 * 1024)
            if not chunk:
                break
            buf.extend(chunk)
        e = err.read().decode().strip()
        rc = chan.recv_exit_status()
        if rc != 0:
            print(f"  [pull-fail] {remote_path}: rc={rc} err={e[:120]}")
            return False
        local_path.write_bytes(bytes(buf))
        return True
    except Exception as e:
        print(f"  [pull-fail] {remote_path}: {type(e).__name__} {e}")
        return False


def main():
    cli = ssh_client()
    LOCAL.mkdir(exist_ok=True)
    changed = []

    for sid in PLAN_SIDS:
        rdir = f"{REMOTE}/{sid}"
        local_dir = LOCAL / sid
        entries = list_remote(cli, rdir)
        if not entries:
            print(f"[skip] {sid} 远端无目录")
            continue
        local_dir.mkdir(exist_ok=True)

        # 1) c*.json / agent_c*.json / sweep_summary.json
        for fn in entries:
            if not fn.endswith(".json"):
                continue
            r, l = f"{rdir}/{fn}", local_dir / fn
            if DRY_RUN:
                print(f"[dry] {r} -> {l}")
            else:
                if fetch_remote_file(cli, r, l):
                    changed.append(f"{sid}/{fn}")

        # 2) evalscope 原始 (钦定全量, --evalscope 时)
        if WITH_EVAL:
            for shard in list_remote(cli, f"{rdir}/evalscope"):
                if not shard.startswith(f"{SIDS_KEY(sid)}-c"):
                    continue
                shard_dir = f"{rdir}/evalscope/{shard}"
                # 2a) shard 顶层文件: benchmark.log / perf_report.html / performance_summary.txt
                for fn in list_remote(cli, shard_dir):
                    if fn in ("benchmark.log", "perf_report.html", "performance_summary.txt"):
                        r, l = f"{shard_dir}/{fn}", local_dir / "evalscope" / shard / fn
                        if DRY_RUN:
                            print(f"[dry] {r} -> {l}")
                        else:
                            if fetch_remote_file(cli, r, l):
                                changed.append(f"{sid}/evalscope/{shard}/{fn}")
                # 2b) parallel_<n>_number_<m>/ 下所有 benchmark_*.json / workload_*.json / benchmark_data.db
                for sub in list_remote(cli, shard_dir):
                    if not sub.startswith("parallel_"):
                        continue
                    sub_dir = f"{shard_dir}/{sub}"
                    for fn in list_remote(cli, sub_dir):
                        if not (fn.startswith("benchmark_") or fn.startswith("workload_")):
                            continue
                        r, l = f"{sub_dir}/{fn}", local_dir / "evalscope" / shard / sub / fn
                        if DRY_RUN:
                            print(f"[dry] {r} -> {l}")
                        else:
                            if fetch_remote_file(cli, r, l):
                                changed.append(f"{sid}/evalscope/{shard}/{sub}/{fn}")

    cli.close()

    # 追加台账
    log_fp = HERE / "LOG_LIMIT_RUN.md"
    with open(log_fp, "a", encoding="utf-8") as f:
        f.write(f"\n## {datetime.now():%Y-%m-%d %H:%M:%S} pull_limit_results\n")
        f.write(f"- dry={DRY_RUN} evalscope={WITH_EVAL}\n")
        f.write(f"- 拉回 {len(changed)} 个文件\n")
        for c in changed[:30]:
            f.write(f"  - {c}\n")
        if len(changed) > 30:
            f.write(f"  ... 另有 {len(changed)-30} 个\n")
    print(f"[done] 拉回 {len(changed)} 个文件, 台账 → {log_fp.name}")


def SIDS_KEY(sid: str) -> str:
    return sid  # evalscope shard 前缀与 sid 相同


if __name__ == "__main__":
    main()
