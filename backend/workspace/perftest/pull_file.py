# -*- coding: utf-8 -*-
"""从阿里云压测机把文件拉回本地（sftp 子系统在本机不可用，改走 exec + base64 分块）

背景：paramiko 的 sftp.put/get 对这台机器直接 ENOENT（子系统被限制），
push 方向早已改用 base64 分块（push_file.py），pull 方向同理。

用法:
    python pull_file.py <远端路径> <本地路径> [--chunk 90000]

要点：
  - 每块命令长度必须 < 128KB（Linux MAX_ARG_STRLEN），默认 90KB 留余量；
  - 远端分块用 dd 按字节切片后 base64，保证不破坏 UTF-8 边界（不按行切）；
  - 断点续传：本地已存在 .part 时从已有块数继续；
  - 结束后校验 md5（远端 md5sum vs 本地）。
"""
from __future__ import annotations

import base64
import hashlib
import os
import shlex
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from creds import ssh_client  # noqa: E402


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def remote_exec(cli, command, timeout=60, elevated=False):
    if elevated:
        from creds import sudo_exec
        return sudo_exec(cli, "bash -lc " + shlex.quote(command), timeout=timeout)
    return cli.exec_command(command, timeout=timeout)


def remote_md5(cli, remote, elevated=False):
    _, o, _ = remote_exec(cli, f"md5sum '{remote}'", timeout=120, elevated=elevated)
    line = o.read().decode().strip()
    return line.split()[0] if line else ""


def remote_size(cli, remote, elevated=False):
    _, o, _ = remote_exec(cli, f"stat -c %s '{remote}'", timeout=60, elevated=elevated)
    return int(o.read().decode().strip() or 0)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    remote, local = sys.argv[1], sys.argv[2]
    chunk = 90000
    if "--chunk" in sys.argv:
        chunk = int(sys.argv[sys.argv.index("--chunk") + 1])
    elevated = "--sudo" in sys.argv

    cli = ssh_client()
    try:
        size = remote_size(cli, remote, elevated=elevated)
        if size <= 0:
            print(f"!! 远端文件不存在或为空: {remote}")
            return 2
        nblk = (size + chunk - 1) // chunk
        part = local + ".part"
        os.makedirs(os.path.dirname(os.path.abspath(local)), exist_ok=True)

        # 远端先分块落盘（一次完成，后续每块只读一小段）
        blkdir = f"/tmp/_pull_{os.path.basename(remote)}_{os.getpid()}"
        _, o, e = remote_exec(
            cli,
            f"rm -rf {blkdir} && mkdir -p {blkdir} && split -b {chunk} -d -a 5 '{remote}' {blkdir}/blk && "
            f"ls {blkdir} | wc -l", timeout=600, elevated=elevated)
        nremote = int(o.read().decode().strip() or 0)
        print(f"远端 {remote}  {size} 字节 → {nremote} 块", flush=True)

        start = 0
        if os.path.exists(part):
            start = os.path.getsize(part) // chunk
            print(f"断点续传: 已有 {start} 块", flush=True)
        fout = open(part, "ab")
        try:
            t0 = time.time()
            for i in range(start, nremote):
                fn = f"{blkdir}/blk{i:05d}"
                for attempt in range(3):
                    try:
                        _, o, e = remote_exec(cli, f"base64 -w0 {fn}", timeout=180, elevated=elevated)
                        b64 = o.read().decode().strip()
                        if not b64 and attempt < 2:
                            raise IOError("空块")
                        break
                    except Exception as ex:
                        print(f"  块{i} 重试({attempt + 1}/3): {type(ex).__name__}", flush=True)
                        time.sleep(2)
                fout.write(base64.b64decode(b64))
                if i % 50 == 0 or i == nremote - 1:
                    fout.flush()
                    pct = (i + 1) / nremote * 100
                    print(f"  {i + 1}/{nremote} ({pct:.0f}%) {time.time() - t0:.0f}s", flush=True)
        finally:
            fout.close()
            _, _, _ = remote_exec(cli, f"rm -rf {blkdir}", timeout=120, elevated=elevated)

        if os.path.exists(local):
            os.remove(local)
        os.replace(part, local)

        lm, rm = _md5(local), remote_md5(cli, remote, elevated=elevated)
        ok = lm == rm
        print(f"{'✓' if ok else '✗'} {local}  {os.path.getsize(local)} 字节  md5 {lm[:8]} "
              f"{'==' if ok else '!='} 远端 {rm[:8]}")
        return 0 if ok else 3
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
