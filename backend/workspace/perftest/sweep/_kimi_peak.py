"""KIMI-K3 极限产能 — 真拐吞吐读数."""
import json, re
from pathlib import Path

BASE = Path(r"D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\results_limit_break")

for sid_dir in ("S-KIMI-WATER_DS-LIMIT", "S-KIMI-WATER_AGENT-LIMIT"):
    p = BASE / sid_dir
    print(f"\n=== {sid_dir} ===")
    rows = []
    for f in sorted(p.glob("c*.json")) + sorted(p.glob("agent_c*.json")):
        m = re.match(r"(?:agent_)?c(\d+)\.json", f.name)
        if not m: continue
        conc = int(m.group(1))
        j = json.load(open(f, encoding="utf-8"))
        fl = j.get("flat") or {}
        rows.append((
            conc,
            fl.get("total_requests"),
            fl.get("failed_requests"),
            fl.get("error_rate"),
            fl.get("rps"),
            fl.get("test_duration_s"),
            fl.get("avg_in_tokens"),
            fl.get("avg_out_tokens"),
            fl.get("tok_s"),          # 输出吞吐
            fl.get("total_tok_s"),    # 总吞吐(入+出)
        ))
    # 表头
    print(f"{'c':>5} {'total':>8} {'fail':>7} {'err%':>6} {'rps':>7} {'dur_s':>7} {'in_tok':>7} {'out_tok':>8} {'out_tok/s':>10} {'total_tok/s':>12}")
    rows.sort()
    for r in rows:
        c, t, f_, e, rps, dur, it, ot, tks, ttks = r
        print(f"c{c:<4} {t:>8,} {f_:>7,} {e:>6.2f} {rps:>7.2f} {dur:>7.1f} {it:>7.1f} {ot:>8.1f} {tks:>10.2f} {ttks:>12.2f}")
    # 真拐 = out_tok/s 最大的档
    valid = [r for r in rows if r[8] and r[3] is not None and r[3] < 5]
    if valid:
        peak = max(valid, key=lambda r: r[8])
        # r tuple: c,total,fail,err,rps,dur,in_tok,out_tok,out_tok/s,total_tok/s
        out_tps = peak[8]; total_tps = peak[9]
        print(f"  >> 真拐 = c{peak[0]}: 输出吞吐 {out_tps:.2f} tok/s, 总吞吐 {total_tps:.2f} tok/s, rps={peak[4]:.2f}, err={peak[3]:.2f}%")
        print(f"     该档输入 tok/s = {total_tps - out_tps:.2f}")
        print(f"     24h 输出 tok = {out_tps*86400:,.0f}")
        print(f"     24h 输入 tok = {(total_tps-out_tps)*86400:,.0f}")
        print(f"     24h 合计 tok = {total_tps*86400:,.0f}")
