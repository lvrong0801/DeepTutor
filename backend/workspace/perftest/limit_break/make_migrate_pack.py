"""打 LIMIT_BREAK 迁移包 — 拉到任何 Linux 机器 bash bootstrap.sh 就能跑.

包里有什么:
  plans/                      6 个 plan (DS/GLM/KIMI × DS/AGENT)
  runtime/tier_runner.py      evalscope TierRunner (与压测机 md5 一致)
  runtime/io_profiles.py      备用 (plan 走 io 分支时 import)
  runtime/creds.py            API keys + 网关 + 红线常量 (与压测机一致)
  run_local.py                本地化 driver (路径改造成本机)
  limit_break_run.sh          串行 driver (压测机原版, 适合 nohup)
  bootstrap.sh                一键装依赖
  README.md                   迁移使用说明

产物: LIMIT_BREAK_migrate_<UTC ts>.tar.gz 放在 limit_break/ 同级目录.
"""
from __future__ import annotations

import io
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # limit_break/
ROOT = HERE.parent                               # perftest/

TS = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
PACK_DIR_NAME = f"LIMIT_BREAK_migrate_{TS}"
OUT_TGZ = HERE / f"{PACK_DIR_NAME}.tar.gz"

MIGRATE_README = """# LIMIT_BREAK 迁移包

## 这是什么
DeepTutor testlab 平台侧 LIMIT_BREAK 极限并发探场景的**完整可携式压测包**。
拉到任何 Linux 机器(阿里云 ECS、物理机、容器内都行), 跑 `bash bootstrap.sh` 就能用。

## 内含
```
plans/runtime/run_local.py/limit_break_run.sh/bootstrap.sh/README.md
```

## 使用
```bash
tar xzf LIMIT_BREAK_migrate_<ts>.tar.gz
cd LIMIT_BREAK_migrate_<ts>
bash bootstrap.sh                                                   # 装依赖 1-3 min
# 验证一档
./.venv/bin/python run_local.py S-KIMI-WATER_DS-LIMIT --only 144 --key-idx 0
# KIMI 五 key 分片 (压测机原始形态, 等价 limit_break_run.sh 的 multi_key 分支)
for i in 0 1 2 3 4; do
  nohup ./.venv/bin/python run_local.py S-KIMI-WATER_DS-LIMIT \\
    --key-idx $i > results_limit_break_local/_k${i}.log 2>&1 &
done
```

## 与压测机 101.201.72.11 的差异
| 项 | 压测机原始 | 迁移包 |
|---|---|---|
| 依赖 | /root/perftest/server_bundle_scenarios/.venv | .venv (bootstrap.sh 现场装) |
| evalscope | 自供 deps 目录 | pip install evalscope[perf]==1.14.1 |
| outputs_dir | /root/perftest/all_v2/results_limit_break | ./results_limit_break_local |
| 入口 | nohup bash limit_break_run.sh | ./.venv/bin/python run_local.py |

## 红线 (与压测机一致)
- 钦定硬顶 DS/GLM 256, KIMI 192 (KIMI 5 keys 分片)
- min_success_ratio=0.0 失败也跑满
- 网关 `http://39.107.51.102:50002/v1/chat/completions` 生产, 谨慎再压

## 迁移到其他压测机
1. 上传: `scp LIMIT_BREAK_migrate_*.tar.gz root@<new_host>:/root/`
2. ssh 到新机: `tar xzf LIMIT_BREAK_migrate_*.tar.gz && cd LIMIT_BREAK_migrate_* && bash bootstrap.sh`
3. 跑: `nohup bash limit_break_run.sh > results_limit_break_local/_queue.log 2>&1 &`
   或逐 plan `./.venv/bin/python run_local.py S-DS-WATER_DS-LIMIT --key-idx 0`
"""


def add_bytes(tf: tarfile.TarFile, arcname: str, data: bytes) -> None:
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mtime = time.time()
    tf.addfile(info, io.BytesIO(data))


def add_file(tf: tarfile.TarFile, src: Path, arcname: str) -> None:
    tf.add(str(src), arcname=arcname, recursive=False)


def main() -> None:
    files: list[tuple[Path, str]] = [
        # 6 plan
        *[(p, f"{PACK_DIR_NAME}/plans/{p.parent.name}/{p.name}")
          for p in sorted((HERE / "plans").glob("*/S-*-LIMIT.json"))],
        # runtime
        (HERE / "runtime" / "tier_runner.py", f"{PACK_DIR_NAME}/runtime/tier_runner.py"),
        (HERE / "runtime" / "io_profiles.py", f"{PACK_DIR_NAME}/runtime/io_profiles.py"),
        (ROOT / "creds.py", f"{PACK_DIR_NAME}/runtime/creds.py"),
        # drivers
        (HERE / "run_local.py", f"{PACK_DIR_NAME}/run_local.py"),
        (HERE / "limit_break_run.sh", f"{PACK_DIR_NAME}/limit_break_run.sh"),
        (HERE / "bootstrap_migrate.sh", f"{PACK_DIR_NAME}/bootstrap.sh"),
    ]

    # 校验都存在
    for src, _ in files:
        if not src.is_file():
            print(f"[fatal] 缺文件 {src}", file=sys.stderr)
            sys.exit(2)

    with tarfile.open(OUT_TGZ, "w:gz") as tf:
        for src, arc in files:
            add_file(tf, src, arc)
            print(f"  + {arc}  ({src.stat().st_size}B)")
        add_bytes(tf, f"{PACK_DIR_NAME}/README.md", MIGRATE_README.encode("utf-8"))
        print(f"  + {PACK_DIR_NAME}/README.md  ({len(MIGRATE_README)}B)")

    sz = OUT_TGZ.stat().st_size
    print()
    print(f"[done] {OUT_TGZ.name}  size={sz/1024:.0f}K")
    print()
    print("测试解压:")
    print(f"  tar tzf {OUT_TGZ.name} | head -20")
    print(f"  tar xzf {OUT_TGZ.name} -C /tmp/test_migrate/ && cd /tmp/test_migrate/{PACK_DIR_NAME} && bash bootstrap.sh")


if __name__ == "__main__":
    main()
