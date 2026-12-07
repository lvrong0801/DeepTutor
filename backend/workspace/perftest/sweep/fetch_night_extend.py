# -*- coding: utf-8 -*-
"""拉取昨晚夜间链路的 EXTEND 结果 + NIGHT_* 标记到本地 results_night_extend/（只读，不动远端）"""
import io
import os
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import ssh_client  # noqa: E402

LOCAL = os.path.join(HERE, "results_night_extend")


def main():
    cli = ssh_client()
    try:
        cmd = ("cd /root/perftest/sweep && tar czf /tmp/night_ext_all.tgz results_extend "
               "NIGHT_DONE NIGHT_INFLECTION.json NIGHT_GLM_GATE.json NIGHT_GLM_SKIPPED "
               "NIGHT_PROGRESS.json night_pipeline.log 2>/dev/null; ls -l /tmp/night_ext_all.tgz")
        _, out, _ = cli.exec_command(cmd, timeout=300)
        print(out.read().decode().strip())
        sftp = cli.open_sftp()
        buf = io.BytesIO()
        sftp.getfo("/tmp/night_ext_all.tgz", buf)
        sftp.close()
        buf.seek(0)
        os.makedirs(LOCAL, exist_ok=True)
        with tarfile.open(fileobj=buf, mode="r:gz") as tf:
            tf.extractall(LOCAL)
        print("解压完成 ->", LOCAL, time.strftime("%F %T"))
    finally:
        cli.close()


if __name__ == "__main__":
    main()
