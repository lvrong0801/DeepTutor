"""把 LIMIT_BREAK 在平台侧+本地+远端三处统一收口为「LIMIT_BREAK」单一品牌。

动作:
1. 平台: 在 PR-1 下建一个名为 "LIMIT_BREAK" 的 perf_scenario 文件夹,
   把 [LIMIT_BREAK] 前缀的 6 个场景 (PS-042~047) 全部 PATCH 到这个文件夹下
   (此前散在 DS/GLM/KIMI 模型文件夹, 视觉识别度低)
2. 本地: 在 limit_break/ 下生成一份 README.md 总入口, 索引所有 plans/scripts/logs/docs
3. 远端: 在 /root/perftest/all_v2/results_limit_break/ 下放一个 README.md
   声明这是 LIMIT_BREAK 场景的结果根目录(便于 ssh 上去一眼看懂)

幂等: 已存在的 folder / README 直接复用, 不重复建。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import ssh_client  # noqa: E402

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
FOLDER_NAME = "LIMIT_BREAK"
FOLDER_DESC = (
    "LIMIT_BREAK 极限并发探占位场景集合 "
    "(SSH evalscope TierRunner 执行栈, 不走平台 Locust runner); "
    "plan 在压测机 /root/perftest/all_v2/plans/{DS,GLM,KIMI}/S-*-LIMIT.json, "
    "执行入口 /root/perftest/all_v2/bin/limit_break_run.sh, "
    "结果目录 /root/perftest/all_v2/results_limit_break/. "
    "本地源在 backend/workspace/perftest/limit_break/."
)


def http_json(method: str, url: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", "X-User-Id": "admin"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} → {e.code}: {e.read().decode()}") from e


def find_or_create_folder() -> str:
    # 已存在则复用
    d = http_json("GET", f"{API}/projects/{PROJECT}/folders?folder_type=perf_scenario&page_size=100")
    for f in d.get("data", []):
        if f.get("name") == FOLDER_NAME:
            print(f"[folder] 已存在 id={f['id']}")
            return f["id"]
    # 否则创建
    payload = {"name": FOLDER_NAME, "description": FOLDER_DESC, "folder_type": "perf_scenario"}
    out = http_json("POST", f"{API}/projects/{PROJECT}/folders", payload)
    fid = out["data"]["id"]
    print(f"[folder] 新建 id={fid} name={FOLDER_NAME}")
    return fid


def move_scenarios_to_folder(folder_id: str) -> list[str]:
    d = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios")
    moved = []
    for s in d.get("items", []):
        if not s.get("name", "").startswith("[LIMIT_BREAK]"):
            continue
        if s.get("folder_id") == folder_id:
            print(f"[skip] {s['identifier']} 已在目标文件夹")
            moved.append(s["identifier"])
            continue
        http_json(
            "PATCH",
            f"{API}/projects/{PROJECT}/perf-scenarios/{s['id']}",
            {"folder_id": folder_id},
        )
        print(f"[move] {s['identifier']}: {s['name']} → {FOLDER_NAME}/")
        moved.append(s["identifier"])
    return moved


LOCAL_README = """# LIMIT_BREAK — 极限并发探 (看压力不看判拐)

> 单一口径：**不看 TTFT/error, 一直往上压, 拐点用户事后自己挑**。
> 执行栈: **SSH 压测机 + evalscope TierRunner + multi-key 分片** (与平台 Locust runner 不同, UI 上的"运行"按钮拉不起来)。

## 资产地图

```
limit_break/
├── README.md                       ← 本文件 (总入口)
├── README_SCENARIOS.md             ← 场景设计文档 (v2, 不判拐)
├── HOW_TO_RUN.md                   ← 7 步执行手册
├── LOG_LIMIT_RUN.md                ← 台账 (三次钦定记录 + 推送/注册收口)

├── 场景生成 / 校验
├── make_limit_plans.py             ← 档位生成 (16 档, KIMI 5 keys 分片)
├── guard_tiers.py                  ← 硬顶校验 PASS (不破钦定 DS/GLM 256 KIMI 192)

├── 推送 / 拉取
├── push_limit_to_remote.py         ← plan + driver → 压测机
├── pull_limit_results.py           ← 拉回 evalscope 全量原始 (9 样/档)
├── verify_raw_integrity.py         ← 完整性逐项校验

├── 面板 / 报告
├── fill_multi_key_shards.py        ← multi-key shard 合并填 6 项 lat/tp
├── make_limit_panels.py            ← 逐档 19 项 HTML 面板
├── patch_stage_limit_break.py      ← 接四阶段对比报告

├── 其他
├── _register_to_platform.py        ← 注册到 perf_scenarios 表 (PS-042~047)
├── _unify_limit_break.py           ← 本文件的生成器 (品牌统一收口)

└── plans/                          ← 6 个 plan (DS/GLM/KIMI × DS/AGENT)
    ├── DS/S-DS-WATER_DS-LIMIT.json
    ├── DS/S-DS-WATER_AGENT-LIMIT.json
    ├── GLM/S-GLM-WATER_DS-LIMIT.json
    ├── GLM/S-GLM-WATER_AGENT-LIMIT.json
    ├── KIMI/S-KIMI-WATER_DS-LIMIT.json
    └── KIMI/S-KIMI-WATER_AGENT-LIMIT.json
```

## 三处同名同步

| 位置 | 路径 | 说明 |
|---|---|---|
| 本地 | `backend/workspace/perftest/limit_break/` | 源, 改场景改脚本都在这 |
| 远端 | `/root/perftest/all_v2/plans/{DS,GLM,KIMI}/S-*-LIMIT.json` + `bin/limit_break_run.sh` | 推送产物, md5 已双端校验 |
| 远端结果 | `/root/perftest/all_v2/results_limit_break/` | 压测输出根目录 |
| 平台 | `PR-1 / perf_scenarios / folder='LIMIT_BREAK'` | PS-042~047, UI 入口 |

## 六场景速查

| ID | 名称 | tiers | keys |
|---|---|---|---|
| PS-042 | deepseek Agent形态极限并发探 | 160/192/224/256 | 1 |
| PS-043 | deepseek 数据集形态极限并发探 | 224/256 | 1 |
| PS-044 | glm Agent形态极限并发探 | 224/256 | 1 |
| PS-045 | glm 数据集形态极限并发探 | 224/256 | 1 |
| PS-046 | kimi Agent形态极限并发探 | 128/160/192 | 5 |
| PS-047 | kimi 数据集形态极限并发探 | 144/160/192 | 5 |

## 起跑

```bash
# 压测机 101.201.72.11
nohup bash /root/perftest/all_v2/bin/limit_break_run.sh \
  > /root/perftest/all_v2/results_limit_break/_queue.log 2>&1 &
```

跑完后: `pull_limit_results.py --evalscope` → `verify_raw_integrity.py` → `fill_multi_key_shards.py` → `make_limit_panels.py` → `patch_stage_limit_break.py`
"""


REMOTE_README = """LIMIT_BREAK 极限并发探 — 结果根目录
=====================================

场景: 不看 TTFT/error, 一直往上压 — 拐点用户事后自己挑
plan 位置: /root/perftest/all_v2/plans/{DS,GLM,KIMI}/S-*-LIMIT.json
runner: /root/perftest/all_v2/bin/limit_break_run.sh
执行栈: evalscope TierRunner + multi-key 分片 (KIMI 5 keys, DS/GLM 1 key)
档位总数: 16 (DS 6 + GLM 4 + KIMI 6), 每档 duration 900s + cooldown 30s

红线:
- min_success_ratio = 0.0  失败也跑满, 不提前截断
- 钦定硬顶 DS/GLM 256, KIMI 192 — 任何档位不破

本地源: DeepTutor backend/workspace/perftest/limit_break/
平台占位: PR-1 / perf_scenarios / folder='LIMIT_BREAK' (PS-042~047)

子目录结构:
<SID>/                     ← 一个 LIMIT plan 一个目录, 例如 S-KIMI-WATER_DS-LIMIT/
├── evalscope/             ← evalscope 原始 per-request benchmark_data.db
└── c{n}.json              ← 档位浓缩件 (metrics/percentiles/flat)
_queue.log                 ← limit_break_run.sh 主控日志
"""


def write_local_readme():
    fp = HERE / "README.md"
    fp.write_text(LOCAL_README, encoding="utf-8")
    print(f"[local] wrote {fp}")


def write_remote_readme():
    cli = ssh_client()
    sftp = cli.open_sftp()
    rp = "/root/perftest/all_v2/results_limit_break/README.md"
    with sftp.open(rp, "w") as f:
        f.write(REMOTE_README)
    sftp.close()
    cli.close()
    print(f"[remote] wrote {rp}")


def main() -> None:
    fid = find_or_create_folder()
    moved = move_scenarios_to_folder(fid)
    write_local_readme()
    write_remote_readme()
    print()
    print(f"== 收口完成: folder={FOLDER_NAME} ({fid[:8]}), 场景 {len(moved)} 个 {moved}")


if __name__ == "__main__":
    main()
