"""只读核对数据集/Agent Token原始证据；不发请求、不修改结果库。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path("/root/perftest/all_v2/results_limit_break_20261117")
for scope in ("KIMI", "KIMI_PRO"):
    sid = f"S-{scope}-WATER_DS-LIMIT"
    dbs = list((ROOT / sid / "evalscope").glob("*/parallel_*/benchmark_data.db"))
    for db in dbs:
        con = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
        try:
            schema = [r[1] for r in con.execute("pragma table_info(result)")]
            counts = con.execute("select count(*),sum(success),avg(prompt_tokens),avg(completion_tokens) from result").fetchone()
            sample = con.execute("select prompt_tokens,completion_tokens,success,response_messages from result where success=1 limit 1").fetchone()
            usage = None
            if sample:
                try:
                    response = json.loads(sample[3])
                    usage = (response or {}).get("usage")
                except (TypeError, ValueError):
                    pass
            print(json.dumps({"sid": sid, "db": str(db), "schema": schema,
                              "totals": counts, "sample_usage": usage}, ensure_ascii=False))
        finally:
            con.close()
