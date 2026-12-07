# -*- coding: utf-8 -*-
"""本地唯一远端运维入口：活动任务核对、原子发布、SHA/离线回归、结果镜像。

- --check-active：远程原进程命令行检查，不杀进程。
- --publish  --confirm-deploy：先归档同名新脚本，原子替换，再必跑离线回归。
- --start-calibration：串行Token探针，后台日志和状态文件可恢复。
- --start-all：后台七场景入口；已有运行中MOBILE进程会拒绝再次启动。
- --pull-results：只拉本次专属results，不动既有生产结果。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shlex
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import GW_CHAT, KEY_LIST, MODEL_IDS, ssh_client  # noqa: E402
sys.path.insert(0, str(HERE))
from config import DEFAULT_CAP, DEFAULT_KEY_LIMIT, DEFAULT_MAX_CONCURRENCY  # noqa: E402
from runner import concurrency_ladder  # noqa: E402

REMOTE = "/root/perftest/mobile_perf"
R_CODE = REMOTE + "/bin"
R_RUNTIME = REMOTE + "/runtime.json"
R_RESULTS = REMOTE + "/results"
R_MIG = REMOTE + "/migrations"
# 当前压测机实际保留的是此环境；已核实Python 3.10 / tiktoken 0.14.0可用。
# 不继承已不存在的server_bundle_scenarios/.venv路径，也不为发布安装依赖。
PYTHON = "/root/perftest/venv-evalscope/bin/python"
RUN_FILES = ("config.py", "core.py", "runner.py", "calibrate.py", "reporting.py",
             "prod_metrics_19.py", "offline_test.py")
MARKER = "KIMI_PRO_MOBILE_PERF"


def log(message):
    print(time.strftime("[%F %T]"), message, flush=True)


def execute(client, command, timeout=1800, test=True):
    if isinstance(command, (list, tuple)):
        command = " ".join("'" + str(v).replace("'", "'\\''") + "'" for v in command)
    # 本入口的字符串全部由静态路径、校验过的数字或base64参数组成。
    log("SSH> " + command)
    # 必须让整个shell以root执行：sudo echo > /root/...的重定向仍由普通用户打开。
    remote_command = "/usr/bin/sudo -n /bin/bash -c " + shlex.quote(command)
    _, stdout, stderr = client.exec_command(remote_command, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    if out:
        log(out.rstrip())
    if err:
        log("stderr: " + err.rstrip())
    code = stdout.channel.recv_exit_status()
    if test and code != 0:
        raise RuntimeError(f"远端校验/命令失败 exit={code}")
    return code, out, err


def active(client):
    code, out, _ = execute(client, "pgrep -af '[m]obile_perf/bin/' || true", test=False)
    return [line for line in out.splitlines() if line.strip() and line.split()[0].isdigit()]


def local_sha(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def backup_if_present(client, remote, tag):
    cmd = f"if test -f '{remote}'; then mkdir -p '{R_MIG}' && cp -a '{remote}' '{R_MIG}/{Path(remote).name}.{tag}.bak'; fi"
    execute(client, cmd)


def push_file(client, local, remote):
    data = Path(local).read_bytes()
    chunks = [base64.b64encode(data[i:i + 65000]).decode() for i in range(0, len(data), 65000)]
    execute(client, f"mkdir -p $(dirname '{remote}') && : > '{remote}.b64.pending' && chmod 600 '{remote}.b64.pending'")
    for seg in chunks:
        execute(client, f"printf '%s' '{seg}' >> '{remote}.b64.pending'", timeout=600)
    expr = f"base64 -d '{remote}.b64.pending' > '{remote}.pending'"
    execute(client, expr)
    cmd = (f"test \"$(sha256sum '{remote}.pending' | cut -d' ' -f1)\" = '{local_sha(local)}' && "
           f"mv -f '{remote}.pending' '{remote}' && rm -f '{remote}.b64.pending'")
    execute(client, cmd)
    code, out, _ = execute(client, ["sha256sum", remote])
    if out.split()[0] != local_sha(local):
        raise RuntimeError(f"SHA不一致：{remote}")
    if not Path(local).name == R_RUNTIME.split("/")[-1]:
        execute(client, f"if test -f '{remote}.pending'; then rm -f '{remote}.pending'; fi; if test -f '{remote}.b64.pending'; then rm -f '{remote}.b64.pending'; fi")


def atomic_push_set(client, tag):
    # 全部候选文件先落迁移目录、校验SHA和编译，再原子替换同名脚本。
    execute(client, f"mkdir -p '{R_CODE}' '{R_MIG}'")
    for name in RUN_FILES + ("run_mobile.sh",):
        data = (HERE / name).read_bytes()
        digest = local_sha(HERE / name)
        tmp = f"{R_MIG}/{name}.{tag}.candidate"
        execute(client, f": > '{tmp}.b64' && chmod 600 '{tmp}.b64'")
        for index in range(0, len(data), 65000):
            part = base64.b64encode(data[index:index + 65000]).decode()
            execute(client, f"printf '%s' '{part}' >> '{tmp}.b64'")
        execute(client, f"base64 -d '{tmp}.b64' > '{tmp}' && rm -f '{tmp}.b64'")
        code, out, _ = execute(client, ["sha256sum", tmp])
        if not out.split() or out.split()[0] != digest:
            raise RuntimeError(f"候选文件SHA不一致，拒绝替换：{name}")
        if name.endswith(".py"):
            execute(client, [PYTHON, "-m", "py_compile", tmp])
    for name in RUN_FILES:
        backup_if_present(client, R_CODE + "/" + name, tag)
        execute(client, f"mv '{R_MIG}/{name}.{tag}.candidate' '{R_CODE + '/' + name}'")
    backup_if_present(client, REMOTE + "/run_mobile.sh", tag)
    execute(client, f"mv '{R_MIG}/run_mobile.sh.{tag}.candidate' '{REMOTE}/run_mobile.sh' && chmod 700 '{REMOTE}/run_mobile.sh'")
    execute(client, [PYTHON, "-m", "py_compile"] + [R_CODE + "/" + name for name in RUN_FILES])


def deploy(client):
    if active(client):
        raise RuntimeError("已有移动压测/校准正在运行，不重复发布；请明确停止口令后再处理")
    now_tag = time.strftime("%Y%m%d_%H%M%S")
    atomic_push_set(client, now_tag)
    execute(client, [PYTHON, "-c", "print('remote mobile perf offline regression')"])
    execute(client, ["ls", "-l", R_CODE])
    code, out, err = execute(client, [PYTHON, R_CODE + "/offline_test.py"], timeout=600, test=False)
    if code != 0:
        raise RuntimeError("远端离线回归未通过；请先阅读stdout/stderr后修复，不启动正式测试")
    execute(client, [PYTHON, R_CODE + "/runner.py", "--list-config"])
    # 旧校准/恢复入口与新Key池、扩展计划不兼容；独立归档，不删除原始证据。
    tag = time.strftime("%Y%m%d_%H%M%S")
    execute(client, f"if test -d '{R_RESULTS}' && test -n \"$(ls -A '{R_RESULTS}')\"; then "
                    f"mv '{R_RESULTS}' '{R_MIG}/results.{tag}.previous'; fi && mkdir -p '{R_RESULTS}'")
    if len(KEY_LIST) < 2 or len(KEY_LIST) != len(set(KEY_LIST)):
        raise RuntimeError("发布要求至少两个互不重复的Key；拒绝用Key标签轮换构造并发")
    runtime = {"url": GW_CHAT, "api_keys": list(KEY_LIST), "model": MODEL_IDS["KIMI_PRO"],
               "concurrency_cap": DEFAULT_CAP, "key_limit": DEFAULT_KEY_LIMIT,
               "max_concurrency": DEFAULT_MAX_CONCURRENCY, "extend_on_pass": True,
               "prefix_ratio": .90, "cache_warmups": 4, "cooldown_s": 30, "input_tolerance_pct": 5.0}
    path = Path(tempfile.gettempdir())
    filename = "kimi_pro_mobile_runtime_" + str(os.getpid()) + ".json"
    path = path / filename
    runtime["key_count"] = len(runtime["api_keys"])
    runtime["used_key_fingerprints"] = [__import__("hashlib").sha256(key.encode()).hexdigest() for key in runtime["api_keys"]]
    try:
        path.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
        backup_if_present(client, R_RUNTIME, now_tag)
        push_file(client, path, R_RUNTIME)
    finally:
        path.unlink(missing_ok=True)
    execute(client, ["test", "-f", R_RUNTIME])
    log("部署与远端离线回归通过，尚未启动生产压测。")


def start(client, calibration=False):
    if PYTHON != "/root/perftest/venv-evalscope/bin/python":
        raise RuntimeError("Python使用已核实含tiktoken的压测venv固定绝对路径")
    running = active(client)
    if running:
        raise RuntimeError("已有移动压测进程：\n" + "\n".join(running))
    script = "calibrate.py" if calibration else "runner.py"
    execute(client, ["test", "-f", R_RUNTIME, "-a", "-f", R_CODE + "/runner.py"])
    name = "calibration" if calibration else "run"
    remote_log = R_RESULTS + "/" + name + "_" + time.strftime("%Y%m%d_%H%M%S") + ".log"
    argv = [PYTHON, R_CODE + "/" + script, "--config", R_RUNTIME,
            "--results-dir", R_RESULTS]
    if not calibration:
        argv.append("--all")
    payload = json.dumps(argv + [remote_log], ensure_ascii=False)
    spawn = ("import os,json,sys; a=json.loads(sys.argv[1]); "
             "f=open(a[-1],'a'); p=os.fork(); p and os._exit(0); os.setsid(); "
             "fd=os.open('/dev/null',os.O_RDONLY); os.dup2(fd,0); "
             "os.dup2(f.fileno(),1); os.dup2(f.fileno(),2); os.execv(a[0],a[:-1])")
    execute(client, ["mkdir", "-p", R_RESULTS])
    execute(client, ["python3", "-c", spawn, payload], timeout=60)
    log("已启动独立后台执行器。日志：" + remote_log)
    lines = active(client)
    expected = R_CODE + "/" + script
    if not any(expected in line for line in lines):
        raise RuntimeError("后台进程未确认存活，请读取日志排查：" + remote_log)
    sys.stdout.write("RUNNING " + remote_log + "\n")


def pull(client):
    target = ROOT / "kimi_pro_mobile" / "remote_results"
    target.mkdir(exist_ok=True)
    execute(client, "mkdir -p '/root/perftest/mobile_perf/export' && tar -C '/root/perftest/mobile_perf' -czf '/root/perftest/mobile_perf/export/mobile_results.tar.gz' results runtime.json")
    _, out, _ = execute(client, ["base64", "-w0", "/root/perftest/mobile_perf/export/mobile_results.tar.gz"], timeout=900)
    import base64, tarfile
    archive = target / "mobile_results.tar.gz"
    archive.write_bytes(base64.b64decode(out.strip()))
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(target, filter="data")
    print("镜像：", target)


def main():
    parser = argparse.ArgumentParser(description="Kimi-K3.1-Pro移动性能测试要求；所有正式请求均从压测机发起")
    parser.add_argument("--check-active", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--confirm-deploy", action="store_true")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--start-calibration", action="store_true")
    parser.add_argument("--start-all", action="store_true")
    parser.add_argument("--pull-results", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print("目标：", REMOTE)
        print("远端Python：", PYTHON)
        print("文件与SHA256：")
        for name in RUN_FILES + ("run_mobile.sh",):
            print(" ", name, local_sha(HERE / name))
        print("先归档/校验SHA/替换 → 离线回归 → （可选）串行校准 → --all")
        print("真实Key池大小：", len(KEY_LIST))
        print("基础档位：", concurrency_ladder(
            DEFAULT_CAP, DEFAULT_KEY_LIMIT, len(KEY_LIST), DEFAULT_MAX_CONCURRENCY)[:-1])
        print("256后按成功率动态倍增；请求侧资源不足将独立标记，不冒称模型上限。")
        print("未建立SSH，不启动校准或生产压测。")
        return
    client = ssh_client()
    try:
        if args.check_active:
            print("\n".join(active(client)) or "无活动移动压测/校准进程")
        if args.publish:
            if not args.confirm_deploy:
                parser.error("--publish 需 --confirm-deploy；dry-run先核对")
            deploy(client)
        if args.start_calibration:
            start(client, True)
        if args.start_all:
            start(client, False)
        if args.pull_results:
            pull(client)
        if not (args.check_active or args.publish or args.start_calibration or args.start_all or args.pull_results):
            parser.error("请选 --check-active / --publish / --start-calibration / --start-all / --pull-results")
    finally:
        client.close()


if __name__ == "__main__":
    main()
