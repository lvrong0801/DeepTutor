# -*- coding: utf-8 -*-
"""2026-11-05 新场景脚本批量推送到阿里云压测机

推送目标:
  - 修改/新增 runner -> /root/perftest/all_v2/bin/
  - 同步 make_all_scenarios 和 agent/slo 工具

用法: python push_new_scenarios.py [--dry-run]
"""

import base64
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from creds import ssh_client  # noqa: E402

FILES = [
    # 本地相对路径 → 远端绝对路径
    ("sweep/make_all_scenarios.py", "/root/perftest/sweep/make_all_scenarios.py"),
    ("sweep/ramp_runner.py", "/root/perftest/all_v2/bin/ramp_runner.py"),
    ("sweep/choke_runner.py", "/root/perftest/all_v2/bin/choke_runner.py"),
    ("sweep/prefix_cache_runner.py", "/root/perftest/all_v2/bin/prefix_cache_runner.py"),
    ("agent/agent_runner.py", "/root/perftest/all_v2/bin/agent_runner.py"),
    ("agent/slo_calculator.py", "/root/perftest/all_v2/bin/slo_calculator.py"),
    # 2026-11-06 客户报告体系: 矩阵内核 + 精确长度语料 + 报告生成器 + 稳态 tier_runner
    ("sweep/io_profiles.py", "/root/perftest/all_v2/bin/io_profiles.py"),
    ("sweep/prompt_synth.py", "/root/perftest/all_v2/bin/prompt_synth.py"),
    ("sweep/build_gen_prompts.py", "/root/perftest/all_v2/bin/build_gen_prompts.py"),
    ("sweep/make_gen_matrix.py", "/root/perftest/all_v2/bin/make_gen_matrix.py"),
    ("sweep/plan_timing_estimator.py", "/root/perftest/all_v2/bin/plan_timing_estimator.py"),
    ("sweep/client_report.py", "/root/perftest/all_v2/bin/client_report.py"),
    ("sweep/fetch_long_corpus.py", "/root/perftest/all_v2/bin/fetch_long_corpus.py"),
    ("sweep/tier_runner.py", "/root/perftest/all_v2/bin/tier_runner.py"),
    ("sweep/sweep_orchestrator.py", "/root/perftest/all_v2/bin/sweep_orchestrator.py"),
    ("sweep/run_queue_all_v2.py", "/root/perftest/all_v2/bin/run_queue_all_v2.py"),
    ("sweep/report_meta.json", "/root/perftest/all_v2/bin/report_meta.json"),
]


def log(msg):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def _md5(path):
    import hashlib
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def push_one(cli, local_rel, remote):
    local = os.path.join(HERE, local_rel)
    data = open(local, "rb").read()
    b64 = base64.b64encode(data).decode()
    cmd = f"mkdir -p $(dirname '{remote}') && : > '{remote}.b64'"
    _, out, _ = cli.exec_command(cmd, timeout=60)
    out.read()

    CHUNK = 12000
    for i in range(0, len(b64), CHUNK):
        seg = b64[i:i + CHUNK]
        _, o, e = cli.exec_command(
            f"printf '%s' '{seg}' >> '{remote}.b64'", timeout=60)
        o.read()
        e.read()

    _, o, e = cli.exec_command(
        f"base64 -d '{remote}.b64' > '{remote}' && rm -f '{remote}.b64' && "
        f"md5sum '{remote}' ; chmod +x '{remote}' 2>/dev/null || true", timeout=60)
    r_md5 = o.read().decode().strip().split()[0] if o else ""
    l_md5 = _md5(local)
    ok = (r_md5 == l_md5)
    log(f"  {'✓' if ok else '✗'} {local_rel} -> {remote}  md5 {r_md5[:8]} {'==' if ok else '!='} local {l_md5[:8]}")
    return ok


def main():
    dry_run = "--dry-run" in sys.argv
    cli = ssh_client()
    try:
        all_ok = True
        for local_rel, remote in FILES:
            if dry_run:
                local_abs = os.path.join(HERE, local_rel)
                log(f"  [DRY] {local_rel} -> {remote}")
                continue
            all_ok = push_one(cli, local_rel, remote) and all_ok

        if dry_run:
            log("dry-run 完成")
            return

        # 远端 venv 语法自检（py_compile 逐文件）
        _, o, e = cli.exec_command(
            "cd /root/perftest/all_v2/bin && "
            "/root/perftest/server_bundle_scenarios/.venv/bin/python -m py_compile "
            "agent_runner.py slo_calculator.py ramp_runner.py choke_runner.py prefix_cache_runner.py "
            "io_profiles.py prompt_synth.py make_gen_matrix.py client_report.py fetch_long_corpus.py "
            "tier_runner.py sweep_orchestrator.py run_queue_all_v2.py "
            "&& echo '远端 runner py_compile 全过'", timeout=120)
        log("远端校验: " + o.read().decode().strip())
        err = e.read().decode().strip()
        if err:
            log("  stderr: " + err)
            all_ok = False
        log(f"全部推送完成, 全部 ok={all_ok}")
    finally:
        cli.close()


if __name__ == "__main__":
    main()
