"""LIMIT_BREAK 本地 Grafana watcher — 持续轮询压测机 results_limit_break,
发现新 c{n}.json 就在本地调 grafana_embed 抓 11 项服务端实测,
写回原始 json (本地副本) 并推回压测机；独立恢复结果不改写、不回推。
恢复结果的 Grafana 由 collect_limit_results.py 单独回查，原始结果 SHA 不作为可变缓存键。

为什么本地: 压测机 101.201.72.11 (阿里云华南) 访问不到 10.99.134.3 (公司内网) Grafana.
本地 (开发机) 既能 SSH 到压测机,也能直连 Grafana — 是唯一能串两边的角色.

用法:
  .venv/Scripts/python.exe grafana_watcher.py                  # 持续监听
  .venv/Scripts/python.exe grafana_watcher.py --once           # 只扫一遍
  .venv/Scripts/python.exe grafana_watcher.py --sid S-KIMI-WATER_DS-LIMIT --conc 144
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # limit_break/
ROOT = HERE.parent                              # perftest/
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "runtime"))       # grafana_embed 在这

from creds import ssh_client  # noqa: E402
from creds import SUDO         # noqa: E402  -- 2026-11-09 jstoken 需走 sudo 访问 /root
import grafana_embed          # noqa: E402

R_RESULTS = os.environ.get("LIMIT_RESULTS_ROOT", "/root/perftest/all_v2/results_limit_break_20261117")
LOCAL_MIRROR = HERE / "results_limit_break_20261117_mirror"
LOCAL_MIRROR.mkdir(exist_ok=True)


def log(msg: str):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def list_tier_jsons(cli) -> list[tuple[str, str, int]]:
    """列出远端所有 c{n}.json, 返回 [(sid, remote_path, mtime_int)].
    jstoken 用户访问 /root 需 sudo, 这里走 sudo find."""
    cmd = (f"{SUDO} find {R_RESULTS} -maxdepth 2 "
           "\\( -name 'c*.json' -o -name 'agent_c*.json' \\) -printf '%p %T@\\n' 2>/dev/null")
    _, out, _ = cli.exec_command(cmd, timeout=30)
    rows = []
    for line in out.read().decode().splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        rp, ts_str = parts[0], parts[1]
        try:
            ts = int(float(ts_str))
        except ValueError:
            ts = 0
        if Path(rp).name.startswith("__token_v1_"):
            continue  # 禁止回推改写派生恢复证据；采集器会独立回查其 Grafana 窗口。
        sid = rp.rstrip("/").split("/")[-2]
        rows.append((sid, rp, ts))
    return rows


def pull_json(cli, rp: str, lp: Path) -> dict | None:
    """经 SSH sudo cat 读远端 JSON (jstoken 走不通 SFTP 读 /root)."""
    try:
        _, out, err = cli.exec_command(f"{SUDO} cat {rp}", timeout=30)
        raw = out.read().decode("utf-8", errors="replace")
        if not raw.strip():
            log(f"  pull fail {rp}: empty content, err={err.read().decode()[:120]}")
            return None
        data = json.loads(raw)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return data
    except Exception as e:
        log(f"  pull fail {rp}: {e}")
        return None


def push_json(cli, lp: Path, rp: str) -> bool:
    """经 SSH sudo tee 写回 JSON (替代 SFTP over /root)."""
    try:
        content = lp.read_text(encoding="utf-8")
        # 用 stdin 转发, sudo tee 写
        cmd = f"{SUDO} tee {rp} > /dev/null"
        stdin, _, err = cli.exec_command(cmd, timeout=30)
        stdin.write(content)
        stdin.channel.shutdown_write()
        exit_status = stdin.channel.recv_exit_status()
        e = err.read().decode().strip()
        if exit_status != 0:
            log(f"  push fail {rp}: rc={exit_status} err={e[:200]}")
            return False
        return True
    except Exception as e:
        log(f"  push fail {rp}: {e}")
        return False


def process_one(cli, sid: str, rp: str) -> bool:
    """抓一档: 拉 → 查 grafana → 写回. 返回是否采集了 (False=已采过无需重复)."""
    lp = LOCAL_MIRROR / sid / Path(rp).name
    data = pull_json(cli, rp, lp)
    if data is None:
        return False
    flat = data.get("flat") or {}
    if flat.get("grafana"):
        return False  # 已嵌入, 跳过
    t0 = data.get("t_start") or 0
    t1 = data.get("t_end") or 0
    if not (t0 and t1):
        log(f"  {Path(rp).name}: 缺 t_start/t_end")
        return False
    log(f"  {sid}/{Path(rp).name}: capture t0={t0:.0f} t1={t1:.0f} dt={t1-t0:.1f}s")
    steady = data.get("steady") or {}
    ts = float(steady.get("t_steady_start") or (t0 + float(data.get("discard_s") or 0)))
    if ts >= t1:
        log(f"  {Path(rp).name}: 稳态窗边界无效 ts={ts} t1={t1}")
        return False
    cap = grafana_embed.capture_tier_window(sid, ts, t1)
    if cap is None:
        log(f"    capture returned None (凭据/网络问题), 不阻塞")
        return False
    flat["grafana"] = cap
    data["flat"] = flat
    lp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if push_json(cli, lp, rp):
        s = (cap.get("summary") or {})
        log(f"    embedded kv={s.get('kv_usage')} gen_tok_s={s.get('gen_tok_s')} "
             f"ttft={s.get('ttft_ms')}ms queue={s.get('queue_ms')}ms")
        return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="只扫一遍退出")
    ap.add_argument("--sid", help="只处理某个 sid")
    ap.add_argument("--conc", type=int, help="只处理某个并发档")
    ap.add_argument("--interval", type=int, default=60, help="轮询间隔秒 (默认 60)")
    args = ap.parse_args()

    log(f"grafana_watcher 起  --once={args.once} --sid={args.sid} --conc={args.conc}")
    while True:
        cli = ssh_client(timeout=30)
        try:
            rows = list_tier_jsons(cli)
            log(f"扫到 {len(rows)} 个 c*.json")
            done_new = 0
            for sid, rp, _ts in rows:
                if args.sid and sid != args.sid:
                    continue
                if args.conc and f"c{args.conc}.json" not in rp:
                    continue
                if process_one(cli, sid, rp):
                    done_new += 1
            log(f"本轮新采集 {done_new} 档")
        finally:
            cli.close()
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
