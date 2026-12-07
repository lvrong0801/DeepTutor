"""把 limit_break v3 的 plans / driver / runtime / agent 依赖推到阿里云压测机。

远端是 jstoken + NOPASSWD sudo，SFTP 不能写 /root；统一用 sudo -n + base64/tee 通道。
用法:
    .venv/Scripts/python.exe push_limit_to_remote.py
"""
from __future__ import annotations

import base64
import hashlib
import shlex
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client, sudo_exec  # noqa: E402

R_PLANS = "/root/perftest/all_v2/plans"
R_BIN = "/root/perftest/all_v2/bin"
R_OUT = "/root/perftest/all_v2/results_limit_break_20261117"
R_PROMPTS = "/root/perftest/all_v2/bundle_gen/prompts"

FILES = [
    # runtime / judge
    (HERE / "runtime" / "tier_runner.py", f"{R_BIN}/tier_runner.py"),
    (HERE / "runtime" / "run_tier.py", f"{R_BIN}/run_tier.py"),
    (HERE / "runtime" / "io_profiles.py", f"{R_BIN}/io_profiles.py"),
    (HERE / "runtime" / "slo_profiles.py", f"{R_BIN}/slo_profiles.py"),
    (HERE / "runtime" / "caps.json", f"{R_BIN}/caps.json"),
    (HERE / "runtime" / "model_ids.json", f"{R_BIN}/model_ids.json"),
    (HERE / "runtime" / "capacity_judge.py", f"{R_BIN}/capacity_judge.py"),
    (HERE / "runtime" / "capacity_scan_policy.py", f"{R_BIN}/capacity_scan_policy.py"),
    (HERE / "runtime" / "capacity_scan_controller.py", f"{R_BIN}/capacity_scan_controller.py"),
    (HERE / "runtime" / "capacity_scan_evidence.py", f"{R_BIN}/capacity_scan_evidence.py"),
    (HERE / "runtime" / "capacity_scan_report.py", f"{R_BIN}/capacity_scan_report.py"),
    (HERE / "runtime" / "db_metrics_stream.py", f"{R_BIN}/db_metrics_stream.py"),
    (HERE / "_scratch" / "test_capacity_scan_policy.py", f"{R_BIN}/capacity_scan_offline.py"),
    (HERE / "runtime" / "grafana_embed.py", f"{R_BIN}/grafana_embed.py"),
    (HERE / "runtime" / "validate_tier.py", f"{R_BIN}/validate_tier.py"),
    (HERE / "runtime" / "repair_token_evidence.py", f"{R_BIN}/repair_token_evidence.py"),
    (HERE / "runtime" / "recover_completed_tier.py", f"{R_BIN}/recover_completed_tier.py"),
    (HERE / "_scratch" / "test_agent_audit.py", f"{R_BIN}/agent_audit_offline.py"),
    # agent
    (HERE.parent / "agent" / "agent_runner.py", f"{R_BIN}/agent_runner.py"),
    (HERE.parent / "agent" / "corpus_synth.py", f"{R_BIN}/corpus_synth.py"),
    (HERE.parent / "sweep" / "prod_metrics_19.py", f"{R_BIN}/prod_metrics_19.py"),
    (HERE / "_scratch" / "test_capacity_preflight.py", f"{R_BIN}/capacity_preflight_offline.py"),
    # guard / driver
    (HERE / "guard_tiers.py", f"{R_BIN}/guard_tiers.py"),
    (HERE / "limit_break_run.sh", f"{R_BIN}/limit_break_run.sh"),
    (HERE / "runtime" / "safe_resume_queue.sh", f"{R_BIN}/safe_resume_queue.sh"),
]


def run(cli, cmd: str, timeout: int = 120):
    i, o, e = sudo_exec(cli, cmd, timeout=timeout)
    out = o.read()
    err = e.read()
    rc = o.channel.recv_exit_status()
    if rc != 0:
        raise RuntimeError(f"remote command failed rc={rc}: {err.decode('utf-8', 'replace')[:1500]}")
    return rc, out, err.decode("utf-8", "replace")


def tee_bytes(cli, remote: str, data: bytes, append: bool = False):
    flag = "-a " if append else ""
    i, o, e = sudo_exec(cli, f"tee {flag}'{remote}' >/dev/null", timeout=120)
    i.write(data)
    i.channel.shutdown_write()
    o.read()
    err = e.read().decode("utf-8", "replace")
    rc = o.channel.recv_exit_status()
    if rc != 0:
        raise RuntimeError(f"tee {remote} rc={rc} {err[:200]}")


def push(cli, local: Path, remote: str):
    data = local.read_bytes()
    b64 = base64.b64encode(data).decode()
    rc, _, err = run(cli, f"mkdir -p '{Path(remote).parent.as_posix()}'")
    if rc != 0:
        raise RuntimeError(f"mkdir {remote} failed: {err[:200]}")
    # 清空 b64 临时文件
    tee_bytes(cli, remote + ".b64", b"")
    CHUNK = 12000
    for i in range(0, len(b64), CHUNK):
        tee_bytes(cli, remote + ".b64", b64[i:i + CHUNK].encode(), append=True)
    rc, out, err = run(cli, f"base64 -d '{remote}.b64'")
    if rc != 0:
        raise RuntimeError(f"base64 decode {remote} failed: {err[:200]}")
    tmp_remote = remote + ".pending"
    tee_bytes(cli, tmp_remote, out)
    run(cli, f"rm -f '{remote}.b64'")
    # 校验脚本自己的临时副本 md5，再原子发布，不把 .pending 当作信任源.
    rc, out2, err2 = run(cli, f"md5sum '{tmp_remote}'")
    actual_md5 = out2.decode().split()[0] if out2.split() else ""
    if rc != 0 or actual_md5 != hashlib.md5(data).hexdigest():
        raise RuntimeError(f"待发布文件校验失败 {remote}: {err2[:200]} {actual_md5}")
    if remote.endswith(".py"):
        rc, _, err2 = run(cli, f"/usr/bin/python3 -c 'import py_compile,sys; py_compile.compile(sys.argv[1],cfile=sys.argv[1]+\".pyc\",doraise=True)' '{tmp_remote}'")
        if rc != 0:
            raise RuntimeError(f"待发布脚本编译失败 {remote}: {err2[:300]}")
    rc, _, err2 = run(cli, f"mv -f '{tmp_remote}' '{remote}'")
    if rc != 0:
        raise RuntimeError(f"发布失败 {remote}: {err2[:200]}")

    rc, out, err = run(cli, f"wc -c '{remote}'")
    remote_size = int(out.decode().split()[0]) if out.split() else -1
    local_md5 = hashlib.md5(data).hexdigest()
    rc2, out2, _ = run(cli, f"md5sum '{remote}'")
    remote_md5 = out2.decode().split()[0] if out2.split() else "?"
    print(f"[push] {remote}  {remote_size}/{len(data)}B  md5={local_md5[:8]}"
          f"{' OK' if remote_size == len(data) and remote_md5 == local_md5 else ' MISMATCH'}")
    if remote_size != len(data) or remote_md5 != local_md5:
        raise RuntimeError(f"发布校验失败 {remote}: bytes={remote_size}/{len(data)} "
                           f"md5={remote_md5}/{local_md5}")


def main(*, dataset_only: bool = False):
    deploy_files = [pair for pair in FILES
                    if not dataset_only or "offline.py" not in pair[1]]
    cli = ssh_client()
    try:
        run(cli, f"mkdir -p '{R_PLANS}' '{R_BIN}' '{R_OUT}'")

        # 1) 只推本次三模型 6 个 plan，不动历史 KIMI_PRO
        for mk in ("DS", "KIMI", "KIMI_PRO"):
            for fp in sorted((HERE / "plans" / mk).glob("S-*-LIMIT.json")):
                push(cli, fp, f"{R_PLANS}/{mk}/{fp.name}")

        # 2) 保留式备份本轮变更文件；不覆盖旧备份，不打包原始结果/凭据。
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        backup = f"/root/perftest/pre_limit_agent_audit_{stamp}.tar.gz"
        guarded = [remote for _, remote in deploy_files
                   if not remote.endswith(("agent_audit_offline.py",
                                           "capacity_preflight_offline.py"))]
        archive_source = " ".join("'" + Path(remote).name + "'" for remote in guarded)
        active = run(cli, "ps -C python -C bash -o args= | grep -E "
                          "'limit_break_run[.]sh|[r]un_tier.py|[t]ier_runner.py|[a]gent_runner.py' "
                          "|| true")[1].decode().strip()
        if active:
            raise RuntimeError("部署时发现活动执行进程，保持现场，不替换: " + active[:600])
        rc, _, err = run(cli, "bash -c " + shlex.quote(
            f"tar -C '{R_BIN}' -czf '{backup}' {archive_source} && tar -tzf '{backup}' >/dev/null"))
        if rc != 0:
            raise RuntimeError(f"部署前备份失败，停止部署: {err[:500]}")
        print("[ok] 远端变更脚本已保留备份并校验目录:", backup)
        for local, remote in deploy_files:
            if dataset_only and local.name == "agent_runner.py":
                continue
            if not local.is_file():
                raise FileNotFoundError(local)
            push(cli, local, remote)
        run(cli, f"chmod +x '{R_BIN}/limit_break_run.sh'")

        if dataset_only:
            print("[ok] 数据集链路已发布；旧 Agent 执行器保留，未批准用于新负载")
            return
        # 3) prompt 文件必须在远端，否则 2K/1K 固定 IO 会失败
        missing = []
        for mk in ("DS", "KIMI", "KIMI_PRO"):
            prompt_mk = "KIMI" if mk == "KIMI_PRO" else mk
            p = f"{R_PROMPTS}/{prompt_mk}_2K_2K.txt"
            rc, _, _ = run(cli, f"test -f '{p}'")
            if rc != 0:
                missing.append(p)
        if missing:
            print("[warn] 远端缺 prompt 文件:", ", ".join(missing))
        else:
            print("[ok] 远端 2K/1K prompt 文件齐全")

        # 4) 远端语法校验（系统 python3；venv python 不在 sudo 白名单）
        py = [f"{R_BIN}/{n}" for n in (
            "tier_runner.py", "run_tier.py", "io_profiles.py", "slo_profiles.py",
            "capacity_judge.py", "capacity_scan_policy.py", "capacity_scan_controller.py",
            "capacity_scan_evidence.py", "capacity_scan_report.py", "db_metrics_stream.py",
            "grafana_embed.py", "agent_runner.py",
            "corpus_synth.py", "guard_tiers.py", "validate_tier.py")]
        rc, out, err = run(cli, "/usr/bin/python3 -m py_compile " + " ".join(f"'{p}'" for p in py))
        if rc != 0:
            raise RuntimeError(f"remote py_compile failed: {err[:500]}")
        print("[ok] remote py_compile PASS")
        # 远端保留原始目录语义，执行无网络的完整回归，而不只验证语法。
        for rel in ("runtime", "agent", "sweep", "all_v2/runtime", "all_v2/agent"):
            run(cli, f"mkdir -p '/root/perftest/{rel}'")
        run(cli, "ln -sfn ../bin/validate_tier.py /root/perftest/all_v2/runtime/validate_tier.py && "
                 "ln -sfn ../bin/agent_runner.py /root/perftest/all_v2/agent/agent_runner.py")
        for rel in ("runtime/tier_runner.py", "runtime/run_tier.py",
                    "agent/agent_runner.py", "sweep/prod_metrics_19.py"):
            rc, _, err = run(cli, f"ln -sfn '/root/perftest/all_v2/bin/{Path(rel).name}' "
                                  f"'/root/perftest/{rel}'")
            if rc != 0:
                raise RuntimeError(f"远端回归目录映射失败 {rel}: {err[:200]}")
        run(cli, f"mkdir -p '{R_BIN}/_scratch'")
        rc, out, err = run(cli, f"mkdir -p '/root/perftest/all_v2/_scratch' && "
                                f"TMPDIR='{R_BIN}' /root/perftest/venv-evalscope/bin/python "
                                f"'{R_BIN}/capacity_preflight_offline.py'")
        print(out)
        if rc != 0:
            raise RuntimeError(f"remote offline regression failed: {err[:1000]}")
        print("[ok] remote offline regression PASS")
        run(cli, f"cp '{R_BIN}/agent_audit_offline.py' '{R_BIN}/_scratch/test_agent_audit.py' && "
                 f"TMPDIR='{R_BIN}' /root/perftest/venv-evalscope/bin/python "
                 f"'{R_BIN}/agent_audit_offline.py'")
        print("[ok] remote Agent audit offline regression PASS")
        run(cli, f"rm -f '{R_BIN}/_scratch/test_agent_audit.py'")
        print("[done] 远端准备完成。压测机执行:")
        print(f"  sudo -n nohup bash {R_BIN}/limit_break_run.sh "
              f"> {R_OUT}/_queue.log 2>&1 &")
    finally:
        cli.close()
        for output_chunk in (("stdout", sys.stdout), ("stderr", sys.stderr)):
            try:
                output_chunk[1].flush()
            except (BrokenPipeError, OSError):
                pass


if __name__ == "__main__":
    main(dataset_only="--dataset-only" in sys.argv[1:])
