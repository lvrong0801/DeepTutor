"""将原 capacity_framework 部署到已选压测机，运行唯一队列并回收原证据。"""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import shlex
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from . import perf_capacity, perf_domains, perf_script, perf_ssh

logger = logging.getLogger(__name__)

# stdin 仅在这一进程内接收密钥，然后由同一原始 CLI 启动 run；不落入 argv/文件。
_REMOTE_INSTALL = r'''
import hashlib,json,pathlib,shutil,sys,tarfile
archive=pathlib.Path(sys.argv[1]); destination=pathlib.Path(sys.argv[2]); expected=sys.argv[3]
def sha(path):
 h=hashlib.sha256()
 with path.open('rb') as stream:
  for chunk in iter(lambda:stream.read(1048576),b''):h.update(chunk)
 return h.hexdigest()
if sha(archive)!=expected:raise SystemExit('bundle SHA mismatch')
with tarfile.open(archive,'r:gz') as bundle:
 members=bundle.getmembers()
 if len(members)>64 or any(not m.isfile() or m.issym() or m.islnk() for m in members):raise SystemExit('unsafe bundle')
 for m in members:
  name=pathlib.PurePosixPath(m.name)
  if name.is_absolute() or '..' in name.parts or str(name)!=m.name or '\\' in m.name or '\x00' in m.name:raise SystemExit('unsafe path')
  target=destination.joinpath(*name.parts);target.parent.mkdir(parents=True,exist_ok=True)
  source=bundle.extractfile(m)
  if source is None:raise SystemExit('missing content')
  with source,target.open('xb') as output:shutil.copyfileobj(source,output)
manifest=json.loads((destination/'manifest.json').read_text(encoding='utf-8'))
files=manifest.get('files') or []
if manifest.get('schema')!='deeptutor-capacity-input/v1' or len(files)<3:raise SystemExit('invalid capacity manifest')
for record in files:
 target=destination.joinpath(*pathlib.PurePosixPath(record['path']).parts)
 if not target.is_file() or target.is_symlink() or sha(target)!=record['sha256'] or target.stat().st_size!=record['bytes']:raise SystemExit('payload identity mismatch')
'''

_LAUNCHER = r'''
import json,os,socket,subprocess,sys,pathlib
root=pathlib.Path.cwd(); cfg=json.loads((root/'scenario_config.json').read_text(encoding='utf-8'))
secret=sys.stdin.readline().rstrip('\r\n')
if not secret:raise SystemExit('MODEL_GATEWAY_API_KEY is absent; no plan or model request was issued')
hostname=socket.gethostname()
if hostname != cfg['runtime']['source']['expected_hostname']:raise SystemExit('load-generator hostname mismatch: '+hostname)
framework=root/'framework'; output=root/'results'/cfg['scenario_id']/cfg['run_id']
env=dict(os.environ, MODEL_GATEWAY_API_KEY=secret, PYTHONUNBUFFERED='1')
entry=[sys.executable,str(framework/'capacity.py')]
for command in ('validate','prepare'):
    result=subprocess.run(entry+[command,'--config',str(root/'scenario_config.json'),'--output-root',str(output)],cwd=root,env=env)
    if result.returncode:raise SystemExit(result.returncode)
os.execve(sys.executable,entry+['run','--plan',str(output/'plan.json')],env)
'''


class _CapacityProcess(perf_ssh._ChannelRemoteProcess):
    """取消时发送源框架的 stop，而不是绕过属主状态机杀档。"""

    def __init__(self, *args, plan: str, entry: str, worker: Any = None):
        super().__init__(*args, worker=worker)
        self._plan = plan
        self._entry = entry
        self._worker = worker

    def terminate(self) -> None:
        if self.poll() is not None:
            return
        command = perf_ssh._remote_command(f"{shlex.quote(perf_ssh.DEFAULT_PYTHON)} {shlex.quote(self._entry)} stop --plan {shlex.quote(self._plan)}", self._worker)
        rc, out, err = perf_ssh._control_command(self._client, command, timeout=30)
        if rc != 0:
            raise perf_ssh.RemoteExecutionError(f"原框架 stop 请求失败: {(err or out)[-500:]}")

    def kill(self) -> None:
        # 不凭监控等待秒数强行扼杀原属主；保留现场并等 stop_receipt/真实异常。
        raise perf_ssh.RemoteExecutionError("原框架尚在处理停止清理，未伪称已停止；保留现场等待属主回执")


def _start(client: Any, config: perf_ssh.RemoteWorkerConfig, secret: str, worker: Any) -> _CapacityProcess:
    entry = posixpath.join(config.remote_dir, "framework", "capacity.py")
    plan = posixpath.join(config.remote_dir, "results", config.scenario_identifier, config.run_identifier, "plan.json")
    # launcher 从 stdin 读密钥，再 exec 原 CLI；echo $$ 保留精确 PGID 身份。
    inner = f"echo $$; exec {shlex.quote(config.python_executable)} -c {shlex.quote(_LAUNCHER)}"
    command = perf_ssh._remote_command(f"cd {shlex.quote(config.remote_dir)} && setsid /bin/sh -c {shlex.quote(inner)}", worker)
    transport = client.get_transport()
    if transport is None:
        raise perf_ssh.RemoteExecutionError("SSH transport 不可用")
    channel = transport.open_session(timeout=10)
    stdin = channel.makefile_wb()
    channel.exec_command(command)
    stdout = channel.makefile("rb")
    first = stdout.readline(128)
    text = first.decode("ascii", errors="replace") if isinstance(first, bytes) else str(first)
    if not text.strip().isdigit() or int(text.strip()) <= 0:
        channel.close()
        raise perf_ssh.RemoteExecutionError("产能远端属主未返回合法 PID")
    process = _CapacityProcess(client, channel, stdout, int(text.strip()), plan=plan, entry=entry, worker=worker)
    # Paramiko 的文件 write buffered，必须 flush；密钥绝不会放入命令或远端文件。
    stdin.write(secret.encode("utf-8") + b"\n")
    stdin.flush()
    return process


def _framework_root() -> Path:
    root = perf_domains.workspace_root_for_domain("llm") / "capacity_framework"
    if not root.is_dir() or not (root / "capacity.py").is_file() or not (root / "capacity_kit" / "queue.py").is_file():
        raise perf_ssh.RemoteExecutionError("原始 capacity_framework 尚未完整迁入模型工作区")
    return root


def _upload_archive(path: Path, cfg: dict, scenario: str, run: str, form: str) -> str:
    root = _framework_root()
    members: dict[str, bytes] = {}
    for source in sorted(root.rglob("*.py")):
        if "__pycache__" in source.parts or source.is_symlink() or not source.is_file():
            raise perf_ssh.RemoteExecutionError("框架包含符号链接或非法源码文件")
        members["framework/" + source.relative_to(root).as_posix()] = source.read_bytes()
    members["scenario_config.json"] = json.dumps(
        perf_capacity.source_config(cfg, scenario, run, form), ensure_ascii=False, sort_keys=True, indent=2,
    ).encode("utf-8")
    members["manifest.json"] = json.dumps({
        "schema": "deeptutor-capacity-input/v1", "engine": perf_capacity.ENGINE,
        "files": [{"path": name, "bytes": len(data), "sha256": perf_ssh._sha256_bytes(data)}
                  for name, data in sorted(members.items())],
    }, ensure_ascii=False, sort_keys=True).encode("utf-8")
    with tarfile.open(path, "w:gz") as archive:
        for name, data in sorted(members.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o600, 0
            archive.addfile(info, __import__("io").BytesIO(data))
    input_config = json.loads(members["scenario_config.json"])
    if "api_key" in str(input_config.get("target")):
        raise perf_ssh.RemoteExecutionError("部署配置不得包含 api_key 字段")
    return perf_ssh._sha256_file(path)


def _upload_install(client: Any, archive: Path, archive_sha: str, config: perf_ssh.RemoteWorkerConfig, worker: Any) -> None:
    remote_archive = posixpath.join(config.remote_dir, "capacity-input.tar.gz")
    perf_ssh._upload_file(client, worker, archive, remote_archive, config.run_uuid)
    command = perf_ssh._remote_command(
        f"{shlex.quote(config.python_executable)} -c {shlex.quote(_REMOTE_INSTALL)} "
        f"{shlex.quote(remote_archive)} {shlex.quote(config.remote_dir)} {shlex.quote(archive_sha)}", worker,
    )
    perf_ssh._require_control_ok(client, command, "原产能输入包校验与解包", worker=worker)


def _read_report(evidence_dir: Path, scenario: str, run: str) -> dict:
    report_path = evidence_dir / "results" / scenario / run / "report.json"
    state_path = evidence_dir / "results" / scenario / run / "state.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if report.get("state_phase") != state.get("phase"):
        raise perf_ssh.RemoteExecutionError("报告与 state 终态不一致")
    for observation in report.get("observations") or []:
        evidence = observation.get("evidence") or {}
        name = evidence.get("audit_file")
        path = report_path.parent / "tiers" / f"c{observation.get('concurrency')}" / f"attempt_{observation.get('attempt')}" / str(name)
        if not name or PurePosixPath(name).name != name or not path.is_file():
            raise perf_ssh.RemoteExecutionError("原 SQLite 文件缺失")
        if path.stat().st_size != evidence.get("audit_bytes") or perf_ssh._sha256_file(path) != evidence.get("audit_sha256"):
            raise perf_ssh.RemoteExecutionError("原 SQLite SHA/字节与 state 不一致")
    return report


async def _collect_form_child(run_id: str, live: Any, worker: Any, cfg: dict,
                              project_identifier: str, scenario_identifier: str, form: str) -> tuple[dict | None, str | None]:
    """唯一入口；无本机回退、无 per-tier 分派、无 EvalScope 结果行。"""
    client = None
    process = None
    config = None
    try:
        cfg = perf_capacity.normalize(cfg)
        if not cfg.get("api_key"):
            return None, "产能场景缺少模型网关 API Key；未部署、未准备计划、未发出请求"
        config = perf_ssh.RemoteWorkerConfig(project_identifier, scenario_identifier, str(run_id), "llm")
        cancel_event = getattr(live, "cancel_event", None)
        if cancel_event is not None and cancel_event.is_set():
            return None, "任务已取消，尚未推送产能队列"
        with tempfile.TemporaryDirectory(prefix="deeptutor-capacity-input-") as temporary:
            archive = Path(temporary) / "capacity-input.tar.gz"
            archive_sha = await asyncio.to_thread(_upload_archive, archive, cfg, scenario_identifier, str(run_id), form)
            client = await asyncio.to_thread(perf_ssh._connect, worker)
            await asyncio.to_thread(perf_ssh._require_control_ok, client,
                perf_ssh._remote_command(f"{shlex.quote(config.python_executable)} -c {shlex.quote('import sqlite3,urllib.request,ssl')}", worker),
                "远端标准库依赖预检", worker=worker)
            await asyncio.to_thread(perf_ssh.create_remote_run_dir, client, config, worker)
            await asyncio.to_thread(_upload_install, client, archive, archive_sha, config, worker)
            process = await asyncio.to_thread(_start, client, config, cfg["api_key"], worker)
            live.proc = process
            live.exec_engine = perf_capacity.ENGINE
            _pump = getattr(perf_ssh, "_pump_lines", None)
            payload, rc = await asyncio.to_thread(_pump, process, live, "__CAPACITY_NO_RESULT_LINE__")
            # 正常或异常都尽可能保留远端现场；报告仅在原属主已生成后读取。
            destination = perf_capacity.evidence_root(project_identifier, scenario_identifier, str(run_id))
            if rc != 0:
                try:
                    await asyncio.to_thread(_recover_evidence, client, config, destination, worker)
                except Exception as recovery_error:
                    detail = "；本次异常尚未取得原证据目录: " + str(recovery_error)[-300:]
                else:
                    detail = "；原状态与证据已回收"
                tail = " ".join(getattr(live, "tail_lines", []))[-500:]
                return None, f"原产能队列未正常结束(exit={rc}){detail}。不得自动重试。{tail}"
            evidence = await asyncio.to_thread(_recover_evidence, client, config, destination, worker)
            if cancel_event is not None and cancel_event.is_set():
                return None, "已请求原框架停止；原 SQLite、状态和停止回执已回收"
            if rc != 0:
                return None, f"原产能队列在发流前或测量中退出(exit={rc})；远端 state/日志已保留，未自动重试"
            report = await asyncio.to_thread(_read_report, destination, scenario_identifier, str(run_id))
            remote = {"worker": perf_ssh.worker_public_config(worker), "run_uuid": config.run_uuid,
                      "remote_dir": config.remote_dir, "evidence": evidence}
            return perf_capacity.map_report(report, remote), None
    except asyncio.CancelledError:
        if process is not None and process.poll() is None:
            await perf_ssh.cancel_process(process)
        raise
    except Exception as exc:
        # 不能用错误兜底为本机执行，也不能把缺失 calibration 说成正常测量。
        return None, perf_ssh._safe_error(exc, worker)
    finally:
        if getattr(live, "proc", None) is process:
            live.proc = None
        if client is not None:
            await asyncio.to_thread(client.close)


def _recover_evidence(client: Any, config: perf_ssh.RemoteWorkerConfig, destination: Path, worker: Any = None) -> dict:
    if worker is None:
        raise perf_ssh.RemoteExecutionError("回收产能证据必须绑定已选压测机")
    command = perf_ssh._remote_command(
        f"cd {shlex.quote(config.remote_dir)} && {shlex.quote(config.python_executable)} "
        f"-c {shlex.quote(perf_ssh._REMOTE_PACKAGE_EVIDENCE)} results", worker,
    )
    perf_ssh._require_control_ok(client, command, "原产能证据打包", worker=worker)
    perf_ssh._release_remote_run_dir(client, config, worker)
    with tempfile.TemporaryDirectory(prefix="deeptutor-capacity-evidence-") as temporary:
        staged = Path(temporary)
        archive, manifest = staged / "evidence.tar.gz", staged / "evidence.manifest.json"
        for name, local in (("evidence.tar.gz", archive), ("evidence.manifest.json", manifest)):
            perf_ssh._download_file(client, worker, posixpath.join(config.remote_dir, name), local, config.run_uuid)
        records = perf_ssh._verified_evidence(archive, manifest)
        perf_ssh._new_destination(destination, perf_domains.workspace_root_for_domain("llm"))
        extracted = staged / "extracted"
        with tarfile.open(archive, "r:gz") as bundle:
            for name, record in records.items():
                relative = perf_ssh._safe_member_name(name)
                target = extracted.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = bundle.extractfile(name)
                if source is None:
                    raise perf_ssh.RemoteExecutionError("产能证据读取失败")
                digest = __import__("hashlib").sha256()
                count = 0
                with target.open("xb") as output:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        count += len(chunk)
                        digest.update(chunk)
                        output.write(chunk)
                if count != record["size"] or digest.hexdigest() != record["sha256"]:
                    raise perf_ssh.RemoteExecutionError("产能证据落盘前 SHA 校验失败")
        destination.parent.mkdir(parents=True, exist_ok=True)
        perf_ssh._write_new_files(extracted, destination)
        return {"evidence_dir": str(destination), "files": len(records), "manifest_sha256": perf_ssh._sha256_file(manifest)}


async def collect_capacity_child(run_id: str, live: Any, worker: Any, cfg: dict,
                                 project_identifier: str, scenario_identifier: str) -> tuple[dict | None, str | None]:
    """按选定形态顺序启动独立计划，绝不并发互抢或跨形态共用 state。"""
    cfg = perf_capacity.normalize(cfg)
    records: list[dict] = []
    errors: list[str] = []
    for form in cfg["forms"]:
        metrics, error = await _collect_form_child(
            f"{run_id}-{form.upper()}", live, worker, cfg,
            project_identifier, scenario_identifier, form,
        )
        records.append({"form": form, "status": "failed" if error else "completed",
                        "metrics": metrics, "error_message": error})
        if error:
            errors.append(f"{form.upper()}: {error}")
        # 源测量执行/证据异常保持现场。自动开始另一个同等高负载形态会扩大影响。
        cancel_event = getattr(live, "cancel_event", None)
        if error and not (cancel_event and cancel_event.is_set()):
            break
    successful = [item["metrics"] for item in records if item["metrics"]]
    if not successful:
        return None, "；".join(errors) or "产能场景未选择执行形态"
    combined = {
        "engine": perf_capacity.ENGINE,
        "form": successful[0]["form"] if len(successful) == 1 else "mixed",
        "forms": [item["form"] for item in records],
        "total_requests": sum(int(item["total_requests"]) for item in successful),
        "success": sum(int(item["success"]) for item in successful),
        "failed": sum(int(item["failed"]) for item in successful),
        "capacity_limit_proven": False,
        "rps": max((float(item.get("rps") or 0) for item in successful), default=0),
        "capacity_form_results": records,
        "capacity_tiers": [dict(tier, form=item["form"]) for item in successful for tier in item["capacity_tiers"]],
    }
    combined["error_rate"] = round(combined["failed"] * 100 / combined["total_requests"], 2) if combined["total_requests"] else 0
    return combined, "；".join(errors) or None


__all__ = ["collect_capacity_child"]
