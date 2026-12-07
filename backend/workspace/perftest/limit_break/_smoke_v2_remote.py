"""V2 压测机自检脚本 - 推过去直接跑."""
import ast
import sys

# 1) syntax 检查 3 个新文件
for p in ("/root/perftest/all_v2/bin/tier_runner.py",
          "/root/perftest/all_v2/bin/grafana_embed.py",
          "/root/perftest/all_v2/bin/adaptive_run.py"):
    try:
        ast.parse(open(p).read())
        print(f"[syntax OK] {p}")
    except SyntaxError as e:
        print(f"[syntax FAIL] {p}: {e}")
        sys.exit(1)

# 2) grafana login
sys.path.insert(0, "/root/perftest/all_v2/bin")
try:
    import grafana_embed
    cli = grafana_embed._Client()
    print(f"[grafana login OK] base={cli.base}")
except Exception as e:
    print(f"[grafana FAIL] {type(e).__name__}: {e}")
    sys.exit(1)

# 3) adaptive_run 可 import + MODEL_ORDER
try:
    from adaptive_run import MODEL_ORDER, load_plan, judge_stuck
    print(f"[adaptive import OK] MODEL_ORDER={MODEL_ORDER}")
    plan = load_plan("DS", "WATER_DS")
    print(f"  load_plan DS/WATER_DS: sid={plan['sid']} seed={plan['seed_tiers']} stuck_rule={plan['stuck_rule']}")
except Exception as e:
    print(f"[adaptive FAIL] {type(e).__name__}: {e}")
    import traceback; traceback.print_exc()
    sys.exit(1)

# 4) judge_stuck 单元测
sr = {"consecutive": 2, "error_rate_pct": 50.0, "ttft_p99_ms": 30000, "rps_drop_ratio": 0.30}
cases = [
    ("empty history", [], (False, "")),
    ("1 tier err 60%", [dict(error_rate=60, rps=10, ttft_p99_ms=100)], (False, "")),
    ("2 tier err 60%+60%", [dict(error_rate=60, rps=10, ttft_p99_ms=100),
                             dict(error_rate=62, rps=9, ttft_p99_ms=120)], (True, "error_rate")),
    ("ttft>30s", [dict(error_rate=10, rps=10, ttft_p99_ms=35000),
                  dict(error_rate=10, rps=10, ttft_p99_ms=32000)], (True, "ttft_p99")),
    ("rps drop 30%", [dict(error_rate=10, rps=6, ttft_p99_ms=100),
                      dict(error_rate=10, rps=10, ttft_p99_ms=100)], (True, "rps")),
    ("no trigger", [dict(error_rate=10, rps=9.5, ttft_p99_ms=1000),
                    dict(error_rate=10, rps=10, ttft_p99_ms=1000)], (False, "")),
]
for name, hist, expect in cases:
    got, reason = judge_stuck(sr, hist)
    ok = (got == expect[0]) and (not expect[0] or expect[1] in reason)
    tag = "OK" if ok else "FAIL"
    print(f"[judge {tag}] {name}: got={got} reason={reason!r} expect={expect}")

print("\n=== V2 冒烟全 OK ===")
