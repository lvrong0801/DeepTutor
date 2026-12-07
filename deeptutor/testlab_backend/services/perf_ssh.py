"""受控 SSH 远端性能执行；所有远端副作用都由 ``collect_remote_child`` 显式触发。

这里的 Paramiko policy 与既有 ``infra_exec`` 部署方式兼容，并不表示已固定或校验
主机指纹。测试应替换 ``_connect`` 及通道/SFTP 对象，不能借单元测试连接真实目标。
"""
from __future__ import annotations

import ast
import asyncio
import codecs
import hashlib
import io
import json
import logging
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from uuid import UUID, uuid4

from deeptutor.testlab_backend.models.infra_target import InfraTarget

logger = logging.getLogger(__name__)

DEFAULT_REMOTE_ROOT = "/opt/deeptutor/deeptutor_execution"
DEFAULT_PYTHON = "/opt/deeptutor/venv/bin/python"
REMOTE_STAGE_ROOT = "/tmp/deeptutor-input"
SUDO = "sudo -n --"
RESULT_PREFIX = "PERF_RESULT_JSON::"
MAX_INPUT_FILES = 8
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_TEXT_BYTES = 10 * 1024 * 1024
MAX_EVIDENCE_FILES = 4096
MAX_EVIDENCE_BYTES = 512 * 1024 * 1024
_CONTROL_OUTPUT_LIMIT = 16 * 1024
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RemoteExecutionError(RuntimeError):
    """可安全展示给调用方的远端执行/证据错误。"""


def _component(value: Any, field_name: str) -> str:
    text = str(value or "")
    if not _SAFE_COMPONENT.fullmatch(text) or text in {".", ".."}:
        raise RemoteExecutionError(f"{field_name} 不是受控路径组件")
    return text


def _trusted_executable(value: str) -> str:
    if value != DEFAULT_PYTHON:
        raise RemoteExecutionError("python_executable 只能使用服务端锁定的远端解释器")
    return value


def _trusted_remote_root(value: str) -> str:
    if value != DEFAULT_REMOTE_ROOT or posixpath.normpath(value) != value:
        raise RemoteExecutionError("remote_root 只能使用服务端锁定的执行根目录")
    return value


@dataclass(frozen=True)
class RemoteWorkerConfig:
    project_identifier: str
    scenario_identifier: str
    run_identifier: str
    category: str
    remote_root: str = DEFAULT_REMOTE_ROOT
    python_executable: str = DEFAULT_PYTHON
    run_uuid: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        _component(self.project_identifier, "project_identifier")
        _component(self.scenario_identifier, "scenario_identifier")
        _component(self.run_identifier, "run_identifier")
        if self.category not in {"llm", "business"}:
            raise RemoteExecutionError("远端性能执行仅支持 llm/business，类别不可混用")
        _trusted_remote_root(self.remote_root)
        _trusted_executable(self.python_executable)
        _component(self.run_uuid, "run_uuid")
        try:
            UUID(self.run_uuid)
        except (ValueError, AttributeError) as exc:
            raise RemoteExecutionError("run_uuid 必须是 UUID") from exc

    @property
    def remote_dir(self) -> str:
        return posixpath.join(
            self.remote_root, self.project_identifier, self.scenario_identifier, self.run_uuid,
        )


def worker_public_config(worker: InfraTarget) -> dict[str, Any]:
    """供主线写入父 run.config 的非敏感 worker 快照。"""
    return {
        "id": str(getattr(worker, "id", "") or ""),
        "identifier": str(getattr(worker, "identifier", "") or ""),
        "name": str(getattr(worker, "name", "") or ""),
        "host": str(getattr(worker, "host", "") or ""),
        "port": int(getattr(worker, "port", None) or 22),
        "username": str(getattr(worker, "username", "") or ""),
    }


def _connect(worker: InfraTarget):
    """独立连接层，测试可 monkeypatch；不要记录 worker 密码或私钥内容。"""
    import paramiko

    if getattr(worker, "kind", None) != "ssh" or not (getattr(worker, "password", None) or getattr(worker, "ssh_key_path", None)):
        raise RemoteExecutionError("远端 worker 必须是拥有有效凭据的 SSH InfraTarget；仅平台选中的运行可执行")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs: dict[str, Any] = {
        "hostname": worker.host,
        "port": worker.port or 22,
        "username": worker.username,
        "timeout": 10,
    }
    if worker.ssh_key_path:
        kwargs["key_filename"] = worker.ssh_key_path
    else:
        kwargs["password"] = worker.password
    client.connect(**kwargs)
    return client


class RemoteProcess(Protocol):
    """兼容本地 LiveRun.proc 所需的最小远端进程接口。"""

    pid: int | None
    stdout: Any
    returncode: int | None

    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


def _read_bounded(stream: Any, limit: int = _CONTROL_OUTPUT_LIMIT) -> bytes:
    """限制内存而非停止消费：防止 apt/pip 等长输出填满管道导致子进程僵等。"""
    chunks: list[bytes] = []
    retained = 0
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", errors="replace")
        data = bytes(chunk)
        if retained < limit:
            chunks.append(data[:limit - retained])
            retained += len(chunks[-1])
    return b"".join(chunks)[:limit]


def _control_command(client: Any, command: str, timeout: int = 30) -> tuple[int, str, str]:
    """执行服务固定命令；所有动态参数在进入本函数前必须 shlex.quote。"""
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = _read_bounded(stdout).decode("utf-8", errors="replace")
    err = _read_bounded(stderr).decode("utf-8", errors="replace")
    channel = getattr(stdout, "channel", None)
    if channel is None:
        raise RemoteExecutionError("SSH 控制通道缺少 exit status")
    rc = int(channel.recv_exit_status())
    return rc, out, err


def _require_control_ok(client: Any, command: str, action: str, *, worker: InfraTarget | None = None) -> str:
    rc, out, err = _control_command(client, command)
    if rc != 0:
        detail = (err or out).strip()[-1000:]
        raise RemoteExecutionError(f"{action}失败(exit={rc}): {detail}")
    return out


def _remote_command(command: str, worker: InfraTarget | None) -> str:
    """root 直接执行；普通账号只能以非交互 sudo 运行服务端固定命令。"""
    return f"{SUDO} /bin/sh -c {shlex.quote(command)}" if worker and worker.username != "root" else command


def create_remote_run_dir(client: Any, config: RemoteWorkerConfig, worker: InfraTarget) -> None:
    parent = posixpath.dirname(config.remote_dir)
    mkdir = f"mkdir -p {shlex.quote(parent)} && mkdir {shlex.quote(config.remote_dir)} && chown -R {shlex.quote(worker.username)} {shlex.quote(config.remote_dir)}"
    _require_control_ok(client, _remote_command(mkdir, worker), "远端唯一运行目录创建", worker=worker)


def _transport_path(client: Any, worker: InfraTarget | None) -> str:
    """固定、以登录用户为属主的上传中继，避免普通用户直接写 root 工作区。"""
    username = getattr(client, "_deeptutor_username", None) or getattr(worker, "username", None)
    return posixpath.join(REMOTE_STAGE_ROOT, _component(username, "worker.username"))


def stage_path(client: Any, worker: InfraTarget | None, run_uuid: str, name: str) -> str:
    return posixpath.join(_transport_path(client, worker), _component(run_uuid, "run_uuid"), _component(name, "stage_file"))


def _upload_file(client: Any, worker: InfraTarget, local: Path, remote: str, run_uuid: str) -> None:
    staged = stage_path(client, worker, run_uuid, Path(local).name)
    parent = posixpath.dirname(staged)
    _require_control_ok(client, f"mkdir -p {shlex.quote(parent)} && chmod 700 {shlex.quote(parent)}", "文件传输中继创建")
    sftp = client.open_sftp()
    try:
        sftp.put(str(local), staged)
        sftp.chmod(staged, 0o600)
    finally:
        sftp.close()
    command = f"install -m 600 -o {shlex.quote(worker.username)} -g {shlex.quote(worker.username)} {shlex.quote(staged)} {shlex.quote(remote)}"
    _require_control_ok(client, _remote_command(command, worker), "文件移入受控运行目录", worker=worker)


def _release_remote_run_dir(client: Any, config: RemoteWorkerConfig, worker: InfraTarget) -> None:
    """子进程结束后，仅交还本次 UUID 目录；不放宽父目录、其他运行或 /tmp 的权限。"""
    command = _remote_command(
        f"chown -R {shlex.quote(worker.username)} {shlex.quote(config.remote_dir)}",
        worker,
    )
    _require_control_ok(client, command, "本次运行目录属主交接", worker=worker)


def _download_file(client: Any, worker: InfraTarget, remote: str, local: Path, run_uuid: str) -> None:
    # 打包完成后本 UUID 目录及证据已交还登录账号，直接读取，避免 root 再复制出不可读文件。
    sftp = client.open_sftp()
    try:
        sftp.get(remote, str(local))
    finally:
        sftp.close()


class _ChannelRemoteProcess:
    def __init__(self, client: Any, channel: Any, stdout: Any, pid: int, worker: InfraTarget | None = None) -> None:
        self._client = client
        self._channel = channel
        self._worker = worker
        self.stdout = stdout
        self.pid: int | None = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        if self._channel.exit_status_ready():
            self.returncode = int(self._channel.recv_exit_status())
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None:
            return self.returncode
        if timeout is None:
            self.returncode = int(self._channel.recv_exit_status())
            return self.returncode
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rc = self.poll()
            if rc is not None:
                return rc
            time.sleep(0.05)
        raise subprocess.TimeoutExpired("remote-performance-process", timeout)

    def _signal_group(self, signal: str) -> None:
        if self.pid is None:
            raise RemoteExecutionError("远端进程没有可核验的 PID，未伪造取消")
        if not isinstance(self.pid, int) or self.pid <= 0:
            raise RemoteExecutionError("远端 PID 非法")
        command = _remote_command(f"kill -{signal} -- -{self.pid}", self._worker)
        rc, out, err = _control_command(self._client, command, timeout=10)
        if rc != 0 and self.poll() is None:
            raise RemoteExecutionError(
                f"远端进程组信号发送失败(signal={signal}, exit={rc}): {(err or out).strip()[-500:]}"
            )

    def terminate(self) -> None:
        if self.poll() is None:
            self._signal_group("TERM")

    def kill(self) -> None:
        if self.poll() is None:
            self._signal_group("KILL")


async def cancel_process(process: RemoteProcess, grace_seconds: float = 8) -> None:
    """使用独立控制 exec 关闭精确 PGID；关闭通道本身不代表远端已取消。"""
    if process.pid is None:
        raise RemoteExecutionError("无法取消：远端进程 PID 未登记")
    if process.poll() is not None:
        return
    await asyncio.to_thread(process.terminate)
    try:
        await asyncio.to_thread(process.wait, grace_seconds)
    except subprocess.TimeoutExpired:
        if process.poll() is None:
            await asyncio.to_thread(process.kill)
        await asyncio.to_thread(process.wait, 5)


def _start_remote_process(client: Any, config: RemoteWorkerConfig, worker: InfraTarget | None = None) -> RemoteProcess:
    script = posixpath.join(config.remote_dir, "perf_test.py")
    inner = (
        "echo $$; exec env PYTHONUNBUFFERED=1 "
        f"EVALSCOPE_OUTPUT_DIR={shlex.quote(posixpath.join(config.remote_dir, 'outputs', config.scenario_identifier))} "
        f"{shlex.quote(config.python_executable)} {shlex.quote(script)}"
    )
    # 不能使用固定的场景共享 outputs：每次运行有独立 UUID，取消也不触碰历史目录。
    command = _remote_command(
        f"cd {shlex.quote(config.remote_dir)} && setsid /bin/sh -c {shlex.quote(inner)} 2>&1",
        worker,
    )
    transport = client.get_transport()
    if transport is None:
        raise RemoteExecutionError("SSH transport 不可用")
    channel = transport.open_session(timeout=10)
    channel.exec_command(command)
    stdout = channel.makefile("rb")
    first = stdout.readline(128)
    if isinstance(first, bytes):
        first = first.decode("ascii", errors="replace")
    text = str(first).strip()
    if not text.isdigit() or int(text) <= 0:
        channel.close()
        raise RemoteExecutionError("远端执行器未返回合法 PID，未登记伪进程")
    return _ChannelRemoteProcess(client, channel, stdout, int(text), worker)


def _pump_lines(process: RemoteProcess, live: Any, prefix: str) -> tuple[dict | None, int]:
    """增量 UTF-8 解码 stdout；不调用无参数 read，也不把通道关闭当作退出。"""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""
    payload: dict | None = None

    def consume(line: str) -> None:
        nonlocal payload
        line = line.rstrip("\r\n")
        if not line:
            return
        if line.startswith(prefix):
            if payload is not None:
                raise RemoteExecutionError("远端输出了多个结果行，拒绝选取其一")
            try:
                candidate = json.loads(line[len(prefix):])
            except json.JSONDecodeError as exc:
                raise RemoteExecutionError("结果行 JSON 解析失败") from exc
            if not isinstance(candidate, dict):
                raise RemoteExecutionError("结果行必须是 JSON object")
            payload = candidate
            return
        append = getattr(live, "append_tail", None)
        if callable(append):
            append(line)
        else:
            live.tail_lines.append(line)

    while True:
        fragment = process.stdout.readline(8192)
        if not fragment:
            break
        if isinstance(fragment, bytes):
            pending += decoder.decode(fragment)
        else:
            pending += str(fragment)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            consume(line)
    pending += decoder.decode(b"", final=True)
    if pending:
        consume(pending)
    return payload, int(process.wait())


_LLM_TARGET_PROBE = r'''
import json,ssl,sys,urllib.error,urllib.request
cfg=json.load(sys.stdin)
base=cfg['url'].rstrip('/')
if base.endswith('/chat/completions'):base=base[:-len('/chat/completions')]
request=urllib.request.Request(base+'/models',headers={'Authorization':'Bearer '+cfg['key']})
try:
    with urllib.request.urlopen(request,timeout=8,context=ssl.create_default_context()) as response:
        if response.status!=200:raise SystemExit('模型端点返回 HTTP '+str(response.status))
        body=json.load(response)
except urllib.error.HTTPError as exc:
    raise SystemExit('模型端点返回 HTTP '+str(exc.code))
except Exception as exc:
    raise SystemExit('模型端点不可达: '+type(exc).__name__)
models={item.get('id') for item in body.get('data',[]) if isinstance(item,dict)} if isinstance(body,dict) else set()
if cfg['model'] not in models:raise SystemExit('模型 ID 不存在或大小写不匹配: '+cfg['model'])
print(json.dumps({'model':cfg['model'],'model_list_verified':True},ensure_ascii=False))
'''


async def precheck_llm_target(worker: InfraTarget, cfg: dict) -> dict:
    """从所选压测机探测 /models；密钥只走 stdin，绝不能出现在 argv。"""
    import importlib.util
    from deeptutor.testlab_backend.config.settings import settings
    credential_root = Path(settings.perf_workspace_root).resolve()
    credential_module = credential_root / "creds.py"
    if not credential_module.resolve().is_relative_to(credential_root):
        raise RemoteExecutionError("性能工作区凭据模块越界")
    spec = importlib.util.spec_from_file_location("deeptutor_perf_limits", credential_module)
    if spec is None or spec.loader is None:
        raise RemoteExecutionError("无法加载项目性能参数")
    limits = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(limits)
    CONC_LIMITS, MODEL_IDS = limits.CONC_LIMITS, limits.MODEL_IDS
    model = str(cfg.get("model") or "")
    # 生产和内网网关对同一模型族的 ID 大小写不同；限额按模型族绑定，最终
    # 要求由所选压测机查询到的 /models 逐字包含 cfg.model，绝不静默换名。
    key = next((key for key, value in MODEL_IDS.items() if value.casefold() == model.casefold()), None)
    if key is None:
        raise RemoteExecutionError(f"模型不在项目受支持清单: {model}")
    total_cap, per_key_cap = CONC_LIMITS[key]
    max_concurrency = min(total_cap, per_key_cap * max(1, len(cfg.get("api_keys") or [])))
    tiers = cfg.get("sweep_tiers") or [cfg.get("concurrency") or 1]
    if any(int(level) > max_concurrency for level in tiers):
        raise RemoteExecutionError(f"模型 {model} 的并发档 {tiers} 超出核定上限 {max_concurrency}，请先修改场景，未启动压测")
    client = await asyncio.to_thread(_connect, worker)
    try:
        command = _remote_command(f"{shlex.quote(DEFAULT_PYTHON)} -c {shlex.quote(_LLM_TARGET_PROBE)}", worker)
        stdin, stdout, stderr = await asyncio.to_thread(client.exec_command, command, timeout=20)
        payload = json.dumps({"url": cfg.get("base_url") or "", "key": cfg.get("api_key") or "", "model": cfg.get("model") or ""}).encode("utf-8")
        await asyncio.to_thread(stdin.write, payload)
        await asyncio.to_thread(stdin.flush)
        await asyncio.to_thread(stdin.channel.shutdown_write)
        out = await asyncio.to_thread(_read_bounded, stdout)
        err = await asyncio.to_thread(_read_bounded, stderr)
        rc = await asyncio.to_thread(stdout.channel.recv_exit_status)
        if rc:
            detail = (err or out).decode("utf-8", errors="replace").strip()[-1000:]
            raise RemoteExecutionError(f"压测机模型目标预检失败(exit={rc}): {detail}")
        return json.loads(out.decode("utf-8")) if out else {}
    finally:
        await asyncio.to_thread(client.close)


async def test_worker_runtime(worker: InfraTarget) -> dict:
    """HTTP/WS 层面只展示非敏感环境信息；不启动压测，也不发模型请求。"""
    client = await asyncio.to_thread(_connect, worker)
    checks = {}
    try:
        for category, probe in (("llm", "import evalscope"), ("business", "import locust,pytest")):
            command = _remote_command(f"{shlex.quote(DEFAULT_PYTHON)} -c {shlex.quote(probe)}", worker)
            rc, out, err = await asyncio.to_thread(_control_command, client, command)
            checks[category] = {"available": rc == 0, "error": (err or out).strip()[-500:] if rc else None}
        return {"success": True,
                "ready": {category: result["available"] for category, result in checks.items()},
                "dependencies": checks,
                "remote_root": DEFAULT_REMOTE_ROOT, "python_executable": DEFAULT_PYTHON,
                "message": "SSH 已连接；大模型与业务压测依赖状态如下（两类引擎独立就绪）"}
    except Exception as exc:
        return {"success": False, "ready": False, "dependencies": checks, "message": _safe_error(exc, worker)}
    finally:
        await asyncio.to_thread(client.close)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise RemoteExecutionError(f"{label} 必须是非符号链接的普通文件")
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise RemoteExecutionError(f"{label} 超过单文件 10MiB 限制")


def _script_thresholds(path: Path) -> dict:
    """读取已发送的 THRESHOLDS，避免相信远端额外回报或不可追踪的另套阈值。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id != "THRESHOLDS":
            continue
        call = node.value
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "loads" and len(call.args) == 1):
            value = ast.literal_eval(call.args[0])
            thresholds = json.loads(value) if isinstance(value, str) else value
            if isinstance(thresholds, dict):
                return thresholds
    raise RemoteExecutionError("执行脚本缺少唯一可核验的 THRESHOLDS")


def _rewrite_llm_dataset_path(source: bytes, remote_dataset: str) -> bytes:
    """只改 perf_test.py 中 CONFIG=json.loads(<字面量>) 的 dataset_path。"""
    text = source.decode("utf-8")
    tree = ast.parse(text)
    matches: list[tuple[ast.AST, dict]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        if not isinstance(node.targets[0], ast.Name) or node.targets[0].id != "CONFIG":
            continue
        call = node.value
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "loads" and len(call.args) == 1):
            continue
        literal = call.args[0]
        value = json.loads(ast.literal_eval(literal))
        if not isinstance(value, dict):
            raise RemoteExecutionError("llm CONFIG 必须是 JSON object")
        matches.append((literal, value))
    if len(matches) != 1:
        raise RemoteExecutionError("llm perf_test.py 缺少唯一可核验的 CONFIG")
    literal, config = matches[0]
    config["dataset_path"] = remote_dataset
    replacement = repr(json.dumps(config, ensure_ascii=False, indent=2))
    start, end = literal.col_offset, literal.end_col_offset
    if start is None or end is None:
        raise RemoteExecutionError("无法定位 llm dataset_path 字面量")
    lines = text.splitlines(keepends=True)
    line_index = literal.lineno - 1
    if literal.lineno != literal.end_lineno:
        raise RemoteExecutionError("llm CONFIG 字面量格式不受支持")

    def character_offset(value: int) -> int:
        return len(lines[line_index].encode("utf-8")[:value].decode("utf-8"))

    lines[line_index] = (
        lines[line_index][:character_offset(start)] + replacement
        + lines[line_index][character_offset(end):]
    )
    return "".join(lines).encode("utf-8")


def _validated_script(script_path: str, category: str, project: str, scenario: str) -> Path:
    from deeptutor.testlab_backend.services import perf_domains, perf_script

    expected = perf_script.script_relpath(project, scenario, category)
    if (script_path or "").replace("\\", "/") != expected:
        raise RemoteExecutionError("script_path 与项目/场景/类别不一致")
    path = perf_script.script_abspath(expected)
    root = perf_domains.workspace_root_for_domain(category).resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or resolved.parent != (root / project / scenario).resolve():
        raise RemoteExecutionError("script_path 越过授权性能工作区")
    if path.name != "perf_test.py":
        raise RemoteExecutionError("只允许执行 perf_test.py")
    _regular_file(path, "perf_test.py")
    return path


def _build_upload_archive(
    archive: Path,
    script: Path,
    category: str,
    cfg: dict,
    config: RemoteWorkerConfig,
) -> str:
    """真实读取并校验输入；不允许通过伪数据或额外 artifact 绕过清单。"""
    payloads: dict[str, bytes] = {"perf_test.py": script.read_bytes()}
    if category == "business":
        locust = script.with_name("locustfile.py")
        _regular_file(locust, "locustfile.py")
        payloads["locustfile.py"] = locust.read_bytes()
    else:
        dataset = script.with_name("dataset_prompts.txt")
        configured = cfg.get("dataset_path")
        if configured and not dataset.exists():
            raise RemoteExecutionError("cfg.dataset_path 对应的 dataset_prompts.txt 不存在")
        if dataset.exists():
            _regular_file(dataset, "dataset_prompts.txt")
            if configured and Path(str(configured)).resolve() != dataset.resolve():
                raise RemoteExecutionError("cfg.dataset_path 必须指向场景目录中的 dataset_prompts.txt")
            remote_dataset = posixpath.join(config.remote_dir, "dataset_prompts.txt")
            payloads["dataset_prompts.txt"] = dataset.read_bytes()
            payloads["perf_test.py"] = _rewrite_llm_dataset_path(payloads["perf_test.py"], remote_dataset)
            cfg["dataset_path"] = remote_dataset
    if len(payloads) + 2 > MAX_INPUT_FILES:
        raise RemoteExecutionError("输入包超过 8 文件限制")
    total = sum(len(data) for data in payloads.values())
    if total > MAX_INPUT_BYTES:
        raise RemoteExecutionError("输入包超过 128MiB 限制")
    for name, data in payloads.items():
        if len(data) > MAX_TEXT_BYTES:
            raise RemoteExecutionError("输入文本超过单文件 10MiB 限制")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RemoteExecutionError(f"输入 {name} 不是 UTF-8 文本，疑似 artifact") from exc
    hashes = {name: _sha256_bytes(data) for name, data in sorted(payloads.items())}
    manifest = {
        "version": 1,
        "category": category,
        "project_identifier": config.project_identifier,
        "scenario_identifier": config.scenario_identifier,
        "run_identifier": config.run_identifier,
        "run_uuid": config.run_uuid,
        "total_bytes": total,
        "files": [{"path": name, "size": len(payloads[name]), "sha256": digest}
                  for name, digest in hashes.items()],
    }
    members = {
        **payloads,
        "manifest.json": json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        "files.sha256.json": json.dumps(hashes, sort_keys=True).encode("utf-8"),
    }
    with tarfile.open(archive, "w:gz") as bundle:
        for name, data in sorted(members.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            info.mtime = 0
            bundle.addfile(info, io.BytesIO(data))
    return _sha256_file(archive)


_REMOTE_INSTALL = r'''
import hashlib,json,pathlib,shutil,sys,tarfile
archive=pathlib.Path(sys.argv[1]); destination=pathlib.Path(sys.argv[2]); archive_sha=sys.argv[3]
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1048576),b''):h.update(chunk)
    return h.hexdigest()
if sha(archive)!=archive_sha:raise SystemExit('bundle SHA mismatch')
with tarfile.open(archive,'r:gz') as bundle:
    members=bundle.getmembers()
    if len(members)>8 or any(not member.isfile() or member.issym() or member.islnk() for member in members):
        raise SystemExit('unsafe bundle members')
    for member in members:
        name=pathlib.PurePosixPath(member.name)
        if name.is_absolute() or '..' in name.parts or str(name)!=member.name or '\\' in member.name or '\x00' in member.name:raise SystemExit('unsafe bundle path')
        target=destination.joinpath(*name.parts)
        target.parent.mkdir(parents=True,exist_ok=True)
        source=bundle.extractfile(member)
        if source is None:raise SystemExit('missing bundle content')
        with source,target.open('xb') as output:shutil.copyfileobj(source,output)
manifest=json.loads((destination/'manifest.json').read_text(encoding='utf-8'))
hashes=json.loads((destination/'files.sha256.json').read_text(encoding='utf-8'))
entries=manifest.get('files') or []
paths={entry['path']:entry for entry in entries}
if set(paths)!=set(hashes) or len(paths)!=len(entries):raise SystemExit('manifest mismatch')
for name,digest in hashes.items():
    target=destination.joinpath(*pathlib.PurePosixPath(name).parts)
    if not target.is_file() or target.is_symlink() or sha(target)!=digest:raise SystemExit('payload SHA mismatch')
    if paths[name].get('size')!=target.stat().st_size:raise SystemExit('payload size mismatch')
'''


def _upload_and_install(client: Any, archive: Path, archive_sha: str, config: RemoteWorkerConfig,
                        worker: InfraTarget | None = None) -> None:
    remote_archive = posixpath.join(config.remote_dir, "bundle.tar.gz")
    if worker is None:
        raise RemoteExecutionError("上传输入包必须绑定已选压测机")
    _upload_file(client, worker, archive, remote_archive, config.run_uuid)
    command = _remote_command((
        f"{shlex.quote(config.python_executable)} -c {shlex.quote(_REMOTE_INSTALL)} "
        f"{shlex.quote(remote_archive)} {shlex.quote(config.remote_dir)} {shlex.quote(archive_sha)}"
    ), worker)
    _require_control_ok(client, command, "远端输入包校验/解包", worker=worker)


_REMOTE_PACKAGE_EVIDENCE = r'''
import hashlib,json,pathlib,sys,tarfile
roots=sys.argv[1:]
records={};total=0
for root_name in roots:
    root=pathlib.Path(root_name)
    if root.is_symlink() or not root.is_dir():raise SystemExit('missing evidence root: '+root_name)
    for path in sorted(root.rglob('*')):
        if path.is_symlink():raise SystemExit('non-regular evidence: '+str(path))
        if path.is_dir():continue
        if not path.is_file():raise SystemExit('non-regular evidence: '+str(path))
        relative=path.as_posix()
        if relative.startswith('/') or '..' in pathlib.PurePosixPath(relative).parts or '\\' in relative or '\x00' in relative:raise SystemExit('unsafe evidence path')
        size=path.stat().st_size
        if size>104857600:raise SystemExit('evidence file too large')
        total+=size
        if total>536870912 or len(records)>=4096:raise SystemExit('evidence limits exceeded')
        h=hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1048576),b''):h.update(chunk)
        records[relative]={'sha256':h.hexdigest(),'size':size}
if not records:raise SystemExit('empty evidence')
archive=pathlib.Path('evidence.tar.gz')
with tarfile.open(archive,'w:gz') as bundle:
    for name in sorted(records):
        info=bundle.gettarinfo(name,arcname=name)
        info.mode=0o600
        with pathlib.Path(name).open('rb') as source:bundle.addfile(info,source)
pathlib.Path('evidence.manifest.json').write_text(json.dumps({'version':1,'files':records},sort_keys=True),encoding='utf-8')
'''


def _package_remote_evidence(client: Any, config: RemoteWorkerConfig, category: str,
                             worker: InfraTarget | None = None) -> None:
    roots = ("allure-results", "results") if category == "business" else ("outputs",)
    command = _remote_command((
        f"cd {shlex.quote(config.remote_dir)} && {shlex.quote(config.python_executable)} "
        f"-c {shlex.quote(_REMOTE_PACKAGE_EVIDENCE)} {' '.join(shlex.quote(root) for root in roots)}"
    ), worker)
    _require_control_ok(client, command, "远端证据打包", worker=worker)
    if worker is None:
        raise RemoteExecutionError("证据属主交接必须绑定已选压测机")
    _release_remote_run_dir(client, config, worker)


def _safe_member_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        path.is_absolute() or not path.parts or ".." in path.parts or str(path) != name
        or "\\" in name or "\x00" in name or re.match(r"^[A-Za-z]:", name)
    ):
        raise RemoteExecutionError("证据包包含越界路径")
    return path


def _verified_evidence(archive: Path, manifest_path: Path) -> dict[str, dict]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RemoteExecutionError("证据 manifest 不可读") from exc
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or not files or len(files) > MAX_EVIDENCE_FILES:
        raise RemoteExecutionError("证据 manifest 无有效文件清单")
    total = 0
    for name, record in files.items():
        _safe_member_name(name)
        if not isinstance(record, dict) or not isinstance(record.get("sha256"), str):
            raise RemoteExecutionError("证据 manifest 缺少 SHA")
        size = record.get("size")
        if not isinstance(size, int) or size < 0:
            raise RemoteExecutionError("证据 manifest 文件大小非法")
        total += size
    if total > MAX_EVIDENCE_BYTES:
        raise RemoteExecutionError("证据包超过大小限制")
    with tarfile.open(archive, "r:gz") as bundle:
        members = bundle.getmembers()
        if len(members) != len(files) or any(not member.isfile() or member.issym() or member.islnk()
                                           for member in members):
            raise RemoteExecutionError("证据包含额外文件、目录或链接")
        by_name = {member.name: member for member in members}
        if len(by_name) != len(members) or set(by_name) != set(files):
            raise RemoteExecutionError("证据 tar 与 manifest 不一致")
        for name, member in by_name.items():
            record = files[name]
            if member.size != record["size"]:
                raise RemoteExecutionError("证据文件大小与 manifest 不一致")
            source = bundle.extractfile(member)
            if source is None:
                raise RemoteExecutionError("证据文件不可读取")
            digest = hashlib.sha256()
            count = 0
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                count += len(chunk)
                digest.update(chunk)
            if count != member.size or digest.hexdigest() != record["sha256"]:
                raise RemoteExecutionError("证据文件 SHA 校验失败")
    return files


def _new_destination(path: Path, allowed_root: Path) -> None:
    if path.exists() or path.is_symlink():
        raise RemoteExecutionError(f"证据目标已存在，拒绝覆盖: {path.name}")
    resolved_parent = path.parent.resolve()
    if not resolved_parent.is_relative_to(allowed_root.resolve()):
        raise RemoteExecutionError("证据目标越过授权工作区")


def _write_new_files(staged_root: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    try:
        for source in sorted(staged_root.rglob("*")):
            relative = source.relative_to(staged_root)
            target = destination / relative
            if source.is_symlink():
                raise RemoteExecutionError("本地证据暂存包含非法文件")
            if source.is_dir():
                continue
            if not source.is_file():
                raise RemoteExecutionError("本地证据暂存包含非法文件")
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as incoming, target.open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)
    except Exception:
        # 只删除本函数刚创建且已验证不存在的目录；绝不触碰历史运行目录。
        shutil.rmtree(destination, ignore_errors=True)
        raise


def _evalscope_workspace_root() -> Path:
    """唯一允许新增的本地 EvalScope 远端证据根，不扩展到浏览器给定目录。"""
    from deeptutor.testlab_backend.services import perf_script

    base = perf_script.workspace_root().resolve()
    root = base.with_name("perftest_evalscope")
    if root.name != "perftest_evalscope" or root.parent != base.parent or root.is_symlink():
        raise RemoteExecutionError("perftest_evalscope 不在允许的工作区配置中")
    return root


def _download_restore_evidence(
    client: Any,
    config: RemoteWorkerConfig,
    category: str,
    script: Path,
    worker: InfraTarget | None = None,
) -> dict[str, str]:
    from deeptutor.testlab_backend.services import allure_report

    if worker is None:
        raise RemoteExecutionError("回收证据必须绑定已选压测机")
    _package_remote_evidence(client, config, category, worker)
    with tempfile.TemporaryDirectory(prefix="deeptutor-remote-evidence-") as temporary:
        staged = Path(temporary)
        archive, manifest = staged / "evidence.tar.gz", staged / "evidence.manifest.json"
        for name, destination in (("evidence.tar.gz", archive), ("evidence.manifest.json", manifest)):
            _download_file(client, worker, posixpath.join(config.remote_dir, name), destination, config.run_uuid)
        records = _verified_evidence(archive, manifest)
        names = set(records)
        if category == "business":
            if not any(name.startswith("allure-results/") and name.endswith("-result.json") for name in names):
                raise RemoteExecutionError("业务证据缺少 allure result，不能宣告成功")
            if not any(name.startswith("results/") and name.endswith("_stats.csv") for name in names):
                raise RemoteExecutionError("业务证据缺少 Locust stats CSV，不能宣告成功")
            allure_destination = allure_report.run_results_dir(
                config.project_identifier, config.run_identifier, "perftest", "business",
            )
            results_destination = script.parent / "results" / config.run_identifier
            _new_destination(allure_destination, allure_destination.parents[2])
            _new_destination(results_destination, script.parent)
        else:
            prefix = f"outputs/{config.scenario_identifier}/"
            if not any(name.startswith(prefix) and len(name) > len(prefix) for name in names):
                raise RemoteExecutionError("EvalScope 证据缺少当前 scenario 的 outputs")
            local_root = _evalscope_workspace_root()
            run_destination = local_root / config.project_identifier / config.scenario_identifier / config.run_identifier
            _new_destination(run_destination, local_root)

        extracted = staged / "extracted"
        with tarfile.open(archive, "r:gz") as bundle:
            for name, record in records.items():
                relative = _safe_member_name(name)
                target = extracted.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = bundle.extractfile(name)
                if source is None:
                    raise RemoteExecutionError("证据二次读取失败")
                digest = hashlib.sha256()
                count = 0
                with target.open("xb") as output:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        count += len(chunk)
                        digest.update(chunk)
                        output.write(chunk)
                if count != record["size"] or digest.hexdigest() != record["sha256"]:
                    raise RemoteExecutionError("证据落盘校验失败")

        if category == "business":
            allure_destination.parent.mkdir(parents=True, exist_ok=True)
            results_destination.parent.mkdir(parents=True, exist_ok=True)
            # 两个目标都先验不存在，再写入；任一失败不会让调用方拿到成功指标。
            _write_new_files(extracted / "allure-results", allure_destination)
            try:
                _write_new_files(extracted / "results", results_destination)
            except Exception:
                shutil.rmtree(allure_destination, ignore_errors=True)
                raise
            return {
                "allure_results_dir": str(allure_destination),
                "results_dir": str(results_destination),
            }
        run_destination.parent.mkdir(parents=True, exist_ok=True)
        _write_new_files(extracted, run_destination)
        return {"remote_evidence_dir": str(run_destination), "manifest_sha256": _sha256_file(manifest)}


def _validated_metrics(payload: dict | None, category: str, rc: int, live: Any | None = None) -> dict:
    from deeptutor.testlab_backend.services import perf_evalscope

    if rc != 0:
        lines = list(getattr(live, "tail_lines", None) or [])
        detail = "\n".join(lines[-6:])[-2000:]
        suffix = f"；远端末端输出:\n{detail}" if detail else ""
        raise RemoteExecutionError(
            f"远端执行失败(exit={rc})，不采用结果行伪装成功{suffix}",
        )
    if payload is None:
        raise RemoteExecutionError("远端未产生 PERF_RESULT_JSON 结果(no-result)")
    if payload.get("error"):
        raise RemoteExecutionError(f"远端脚本返回错误: {payload['error']}")
    if category == "llm":
        metrics = perf_evalscope.map_evalscope_result(payload)
    else:
        metrics = dict(payload.get("metrics") or {})
        if not metrics:
            raise RemoteExecutionError("Locust 结果缺少 metrics(no-result)")
    expected_engine = "evalscope" if category == "llm" else "locust"
    if metrics.get("engine") != expected_engine:
        raise RemoteExecutionError(f"结果引擎与类别不一致，应为 {expected_engine}")
    try:
        total = int(metrics.get("total_requests"))
        success = int(metrics.get("success"))
        failed = int(metrics.get("failed"))
    except (TypeError, ValueError) as exc:
        raise RemoteExecutionError("结果缺少合法请求计数") from exc
    if total <= 0:
        raise RemoteExecutionError("结果为零请求，不能作为已执行的性能指标")
    if success < 0 or failed < 0 or success + failed != total:
        raise RemoteExecutionError("结果请求计数不自洽")
    return metrics


def _wall_cap(cfg: dict) -> int:
    """旧接口保留仅作预计窗口，不作为远端执行 deadline 使用。"""
    from deeptutor.testlab_backend.services import perf_runner

    return perf_runner._subprocess_wall_cap(cfg)


def _safe_error(exc: Exception, worker: InfraTarget) -> str:
    message = str(exc)
    for attribute in ("password", "ssh_tunnel_password"):
        secret = getattr(worker, attribute, None)
        if secret:
            message = message.replace(str(secret), "***")
    return f"{type(exc).__name__}: {message}"


async def collect_remote_child(
    run_id: str,
    live: Any,
    worker: InfraTarget,
    category: str,
    script_path: str,
    cfg: dict,
    project_identifier: str,
    scenario_identifier: str,
) -> tuple[dict | None, str | None]:
    """运行一个独立远端 child，只返回实际结果与完整回收的证据。

    ``run_id`` 应为主线分配的安全 child_identifier（如 PFR-001-S1-C1）；其既能用于
    Allure 路径，也被保存进运行快照。远端另用随机 UUID 隔离目录，不复用历史目录。
    本函数绝不回退到本机压测，也不会替主线构造数据库子记录。
    """
    client = None
    process: RemoteProcess | None = None
    config: RemoteWorkerConfig | None = None
    try:
        config = RemoteWorkerConfig(project_identifier, scenario_identifier, str(run_id), category)
        cfg["worker"] = worker_public_config(worker)
        from deeptutor.testlab_backend.services import perf_evalscope
        script = await asyncio.to_thread(
            _validated_script, script_path, category, project_identifier, scenario_identifier,
        )
        cancel_event = getattr(live, "cancel_event", None)
        if cancel_event is not None and cancel_event.is_set():
            return None, "任务被取消，尚未建立远端执行"
        # 请求级超时才属于当前引擎；总运行时长不得被当成异常/终止信号。
        with tempfile.TemporaryDirectory(prefix="deeptutor-remote-input-") as temporary:
            archive = Path(temporary) / "bundle.tar.gz"
            archive_sha = await asyncio.to_thread(
                _build_upload_archive, archive, script, category, cfg, config,
            )
            client = await asyncio.to_thread(_connect, worker)
            # 此函数只在用户已选择运行后调用；预检不包含任何模型/业务请求。
            probe = "import evalscope" if category == "llm" else "import locust, pytest"
            command = _remote_command(f"{shlex.quote(config.python_executable)} -c {shlex.quote(probe)}", worker)
            await asyncio.to_thread(_require_control_ok, client, command, "远端依赖预检", worker=worker)
            await asyncio.to_thread(create_remote_run_dir, client, config, worker)
            await asyncio.to_thread(_upload_and_install, client, archive, archive_sha, config, worker)
            process = await asyncio.to_thread(_start_remote_process, client, config, worker)
            live.proc = process
            logger.info(
                "远端性能 child 已启动 worker=%s run=%s remote_dir=%s",
                config.run_identifier, worker_public_config(worker)["name"], config.remote_dir,
            )
            payload, rc = await asyncio.to_thread(_pump_lines, process, live, RESULT_PREFIX)
            if cancel_event is not None and cancel_event.is_set():
                if process.poll() is None:
                    await cancel_process(process)
                return None, "任务被取消"
            # 阈值失败携带唯一完整结果行，后端独立计算原因；其他非零不得伪装成功。
            failure_reasons = perf_evalscope.evaluate_thresholds(
                payload or {}, _script_thresholds(script),
            ) if category == "llm" and rc == 2 else []
            measurement_failure = (category == "llm" and rc == 2
                                   and payload is not None and bool(failure_reasons))
            metrics = _validated_metrics(
                payload, category, 0 if measurement_failure else rc, live,
            )
            evidence = await asyncio.to_thread(
                _download_restore_evidence, client, config, category, script, worker,
            )
            if measurement_failure:
                metrics["aborted_by_thresholds"] = failure_reasons
            metrics["remote_execution"] = {
                "worker": worker_public_config(worker), "run_uuid": config.run_uuid,
                "remote_dir": config.remote_dir, "evidence": evidence,
                "input_package_sha256": archive_sha,
                "remote_exit_code": rc, "thresholds_passed": not failure_reasons,
            }
            return metrics, None
    except asyncio.CancelledError:
        if process is not None and process.poll() is None:
            try:
                await cancel_process(process)
            finally:
                pass
        raise
    except Exception as exc:  # noqa: BLE001
        error = _safe_error(exc, worker)
        if process is not None:
            try:
                if process.poll() is None:
                    await cancel_process(process)
            except Exception as cancel_exc:  # noqa: BLE001
                error += f"；远端进程终止失败: {_safe_error(cancel_exc, worker)}"
        logger.warning(
            "远端性能 child 失败 worker=%s run=%s: %s",
            worker_public_config(worker)["name"], run_id, error,
        )
        return None, error
    finally:
        if getattr(live, "proc", None) is process:
            live.proc = None
        if client is not None:
            await asyncio.to_thread(client.close)


__all__ = [
    "DEFAULT_PYTHON", "DEFAULT_REMOTE_ROOT", "RemoteExecutionError", "RemoteProcess",
    "RemoteWorkerConfig", "cancel_process", "collect_remote_child", "worker_public_config",
]
