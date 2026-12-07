#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原子部署京东场景代码；不携带密钥，不覆盖活动队列或原始证据。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client, sudo_exec  # noqa: E402


def run(cli, command, timeout=120, check=True):
    _, out, err = sudo_exec(cli, "bash -lc " + shlex.quote(command), timeout=timeout)
    rc = out.channel.recv_exit_status()
    stdout = out.read().decode("utf-8", "replace")
    stderr = err.read().decode("utf-8", "replace")
    if check and rc:
        raise RuntimeError(f"remote rc={rc}: {command}\n{stdout}\n{stderr}")
    return rc, stdout, stderr


def archive_assets():
    contract = json.loads((HERE / "abba_contract.json").read_text(encoding="utf-8"))
    destination = HERE / "_deploy"
    destination.mkdir(exist_ok=True)
    archive = destination / f"{contract['run_id']}.tar.gz"
    paths = [p for p in HERE.iterdir() if p.is_file() and p.suffix in (".py", ".sh", ".json")]
    paths += [p for p in (HERE / "lib").glob("*") if p.is_file()]
    for name in [x["scenario_id"] for x in contract["scenarios"]]:
        directory = HERE / "scenarios" / name
        paths += [directory / "plan.json", directory / "run.py", directory / "run.sh"]
    with tarfile.open(archive, "w:gz") as tf:
        for path in sorted(paths):
            tf.add(path, arcname=path.relative_to(HERE).as_posix())
    return contract, archive


def main():
    contract, archive = archive_assets()
    remote_root = contract["remote_root"]
    if not remote_root.startswith("/root/perftest/jd_performance_abba/JD-"):
        raise SystemExit("远端根路径不在京东隔离范围内")
    payload = base64.b64encode(archive.read_bytes()).decode("ascii")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    token = f"{os.getpid()}-{int(time.time())}"
    tmp_b64 = f"/tmp/jd-baseline-{token}.b64"
    tmp_archive = f"/tmp/jd-baseline-{token}.tar.gz"
    stage = remote_root + ".staging-" + token
    cli = ssh_client(timeout=30)
    try:
        rc, _, _ = cli.exec_command(f": > {shlex.quote(tmp_b64)}", timeout=30)[1].channel.recv_exit_status(), None, None
        if rc:
            raise RuntimeError("无法创建远端上传临时文件")
        for offset in range(0, len(payload), 90000):
            segment = payload[offset:offset + 90000]
            _, out, err = cli.exec_command(f"printf '%s' '{segment}' >> {shlex.quote(tmp_b64)}", timeout=60)
            if out.channel.recv_exit_status():
                raise RuntimeError(err.read().decode("utf-8", "replace")[:500])
        run(cli, f"base64 -d {shlex.quote(tmp_b64)} > {shlex.quote(tmp_archive)} && "
                 f"echo {digest}\\ {shlex.quote(tmp_archive)} | sha256sum -c -")
        # 活动队列绝不重部署；已有目录必须先整体备份。
        active_check = (
            f"if test -f {shlex.quote(remote_root)}/run_state.json; then "
            f"pid=$(python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); "
            f"print(s.get(\"pid\") if s.get(\"status\") in (\"running\",\"preparing\") else \"\")' "
            f"{shlex.quote(remote_root)}/run_state.json); "
            f"if test -n \"$pid\" && test -e /proc/$pid/cmdline && "
            f"tr '\\0' ' ' < /proc/$pid/cmdline | grep -q '[a]bba_queue.py'; then exit 31; fi; fi"
        )
        rc, _, _ = run(cli, active_check, check=False)
        if rc == 31:
            raise RuntimeError("目标目录存在活动京东队列，拒绝部署")
        if rc != 0:
            raise RuntimeError(f"活动执行器检查失败 rc={rc}")
        run(cli, f"test ! -e {shlex.quote(stage)} && mkdir -p {shlex.quote(stage)} && "
                 f"tar -xzf {shlex.quote(tmp_archive)} -C {shlex.quote(stage)} && "
                 f"/root/perftest/venv-evalscope/bin/python -m compileall -q {shlex.quote(stage)} && "
                 f"bash -n {shlex.quote(stage)}/start_remote.sh && bash -n {shlex.quote(stage)}/stop_remote.sh && "
                 f"chmod 755 {shlex.quote(stage)}/start_remote.sh {shlex.quote(stage)}/stop_remote.sh "
                 f"{shlex.quote(stage)}/scenarios/*/run.sh")
        backup = ""
        rc, _, _ = run(cli, f"test -e {shlex.quote(remote_root)}", check=False)
        if rc == 0:
            backup = remote_root + ".backup-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime())
            run(cli, f"mv {shlex.quote(remote_root)} {shlex.quote(backup)}")
        try:
            run(cli, f"mv {shlex.quote(stage)} {shlex.quote(remote_root)}")
        except Exception:
            if backup:
                run(cli, f"mv {shlex.quote(backup)} {shlex.quote(remote_root)}")
            raise
        _, listing, _ = run(cli, f"cd {shlex.quote(remote_root)} && /root/perftest/venv-evalscope/bin/python "
                                 f"abba_queue.py --help >/dev/null && find scenarios -name plan.json -type f | sort | wc -l && "
                                 f"sha256sum abba_contract.json asset_manifest.json")
        print(json.dumps({"status": "deployed", "remote_root": remote_root,
                          "archive_sha256": digest, "backup": backup or None,
                          "remote_verification": listing.strip().splitlines()}, ensure_ascii=False))
        run(cli, f"rm -f {shlex.quote(tmp_b64)} {shlex.quote(tmp_archive)}")
    finally:
        cli.close()


if __name__ == "__main__":
    main()
