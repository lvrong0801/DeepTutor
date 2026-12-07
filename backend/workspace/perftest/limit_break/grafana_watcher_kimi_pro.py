"""KIMI_PRO (Kimi-K3.1-Pro) 首测 — 本地 Grafana watcher (独立版)

与 grafana_watcher.py (三模型 V2) 完全同构, 差异仅 3 处:
1. R_RESULTS 改为  /root/perftest/all_v2/results_limit_break_kimi_pro
2. LOCAL_MIRROR 改为 limit_break/results_limit_break_kimi_pro_mirror/  (不与老镜像混)
3. grafana_embed.MODEL_LABEL 已在 LIMIT_BREAK 侧加了 KIMI_PRO 标签 (见 runtime/grafana_embed.py)

压测机 101.201.72.11 访问不到 Grafana 10.99.134.3 (公司内网), 所以必须本地跑这个
watcher 把 sglang 11 项服务端实测嵌回 c{n}.json, 再推回远端.

用法:
  .venv/Scripts/python.exe grafana_watcher_kimi_pro.py               # 持续监听
  .venv/Scripts/python.exe grafana_watcher_kimi_pro.py --once        # 只扫一遍
  .venv/Scripts/python.exe grafana_watcher_kimi_pro.py --sid S-KIMI_PRO-WATER_DS-LIMIT --conc 128
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # limit_break/
ROOT = HERE.parent                              # perftest/
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "runtime"))

from creds import ssh_client  # noqa: E402
from creds import SUDO         # noqa: E402
import grafana_embed          # noqa: E402

R_RESULTS = "/root/perftest/all_v2/results_limit_break_kimi_pro"
LOCAL_MIRROR = HERE / "results_limit_break_kimi_pro_mirror"
LOCAL_MIRROR.mkdir(exist_ok=True)


def log(msg: str) -> None:
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def list_tier_jsons(cli) -> list[tuple[str, str, int]]:
    cmd = f"{SUDO} find {R_RESULTS} -maxdepth 2 -name 'c*.json' -printf '%p %T@\\n' 2>/dev/null"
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
        sid = rp.rstrip("/").split("/")[-2]
        rows.append((sid, rp, ts))
    return rows


def pull_json(cli, rp: str, lp: Path) -> dict | None:
    try:
        _, out, err = cli.exec_command(f"{SUDO} cat {rp}", timeout=30)
        raw = out.read().decode("utf-8", errors="replace")
        if not raw.strip():
            log(f"  pull fail {rp}: empty, err={err.read().decode()[:120]}")
            return None
        data = json.loads(raw)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return data
    except Exception as e:
        log(f"  pull fail {rp}: {e}")
        return None


def push_json(cli, lp: Path, rp: str) -> bool:
    try:
        content = lp.read_text(encoding="utf-8")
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
    lp = LOCAL_MIRROR / sid / Path(rp).name
    data = pull_json(cli, rp, lp)
    if data is None:
        return False
    flat = data.get("flat") or {}
    if flat.get("grafana"):
        return False
    t0 = data.get("t_start") or 0
    t1 = data.get("t_end") or 0
    if not (t0 and t1):
        log(f"  {Path(rp).name}: 缺 t_start/t_end")
        return False
    log(f"  {sid}/{Path(rp).name}: capture t0={t0:.0f} t1={t1:.0f} dt={t1-t0:.1f}s")
    cap = grafana_embed.capture_tier_window(sid, t0, t1)
    if cap is None:
        log(f"    capture returned None (凭据/网络), 不阻塞")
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
    ap.add_argument("--interval", type=int, default=60, help="轮询间隔秒")
    args = ap.parse_args()

    log(f"grafana_watcher_kimi_pro 起  --once={args.once} --sid={args.sid} --conc={args.conc}")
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
