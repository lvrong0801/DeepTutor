"""perf_ssh 全 mock 契约测试；不得连接真实 worker 或执行任何压测脚本。"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import io
import json
import shlex
import subprocess
import sys
import tarfile
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.testlab_backend.services import perf_evalscope, perf_script
from deeptutor.testlab_backend.services import perf_ssh

PROJECT = "PR-1"
SCENARIO = "PS-001"
RUN = "PFR-001-S1-C1"


def _worker(**changes):
    values = {
        "id": "11111111-1111-1111-1111-111111111111",
        "identifier": "IT-001", "name": "mock-worker", "kind": "ssh", "allow_write": True,
        "host": "worker.invalid", "port": 22, "username": "root",
        "password": "TOP-SECRET-DO-NOT-LOG", "ssh_key_path": None,
        "ssh_tunnel_password": None,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def _config(category="business", **changes):
    values = {
        "concurrency": 1, "duration_seconds": 5, "timeout_seconds": 5,
        "total_requests": 1, "ramp_seconds": 0,
    }
    if category == "llm":
        values.update(model="mock-model", base_url="http://model.invalid/v1", api_key="mock-api-key",
                      max_tokens=8, prompt="离线 mock prompt")
    else:
        values.update(url="http://business.invalid/never-called", method="GET")
    values.update(changes)
    return values


class _Live:
    def __init__(self):
        self.tail_lines = deque(maxlen=50)
        self.cancel_event = asyncio.Event()
        self.proc = None

    def append_tail(self, line):
        self.tail_lines.append(line)


def _scene(tmp_path, monkeypatch, category, *, dataset=False):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    rel = perf_script.script_relpath(PROJECT, SCENARIO, category)
    script = perf_script.script_abspath(rel)
    script.parent.mkdir(parents=True)
    if category == "llm":
        cfg = _config("llm")
        if dataset:
            data = script.with_name("dataset_prompts.txt")
            data.write_text("离线数据 prompt α\n离线数据 prompt β\n", encoding="utf-8")
            cfg["dataset_path"] = str(data)
        source = perf_evalscope.render_llm_script(SCENARIO, "离线场景", cfg, {})
        compile(source, str(script), "exec")
        # 独立脚本与平台共用同一实现，真实执行模板中的阈值函数而非 mock。
        namespace = {}
        exec(source.split("def main():", 1)[0], namespace)
        assert namespace["evaluate_thresholds"](_llm_payload(), {"p95_ms_max": 1}) == [
            "P95 时延 300.0ms > 阈值 1.0ms",
        ]
    else:
        source = "print('fixture only; not executed')\n"
        script.with_name("locustfile.py").write_text("# offline locust fixture\n", encoding="utf-8")
    script.write_text(source, encoding="utf-8")
    return rel, script


def _business_payload(**metric_changes):
    metrics = {
        "engine": "locust", "total_requests": 3, "success": 2, "failed": 1,
        "error_rate": 33.33, "rps": 1.5, "p95_ms": 30.0,
    }
    metrics.update(metric_changes)
    return {"metrics": metrics, "failures": [], "error": None}


def _llm_payload():
    return {
        "metrics": {
            "Total Requests": 2, "Success Requests": 2, "Failed Requests": 0,
            "Req Throughput (req/s)": 1.2, "Avg Latency (s)": 0.2,
            "Avg Output Tokens": 8, "Avg Input Tokens": 4,
        },
        "percentiles": [
            {"Percentiles": "95%", "Latency (s)": 0.3, "TTFT (ms)": 80},
        ],
    }


def _evidence_bytes(files):
    records = {}
    for name, data in files.items():
        records[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as bundle:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return archive_buffer.getvalue(), json.dumps({"version": 1, "files": records}).encode("utf-8")


def _business_evidence():
    return _evidence_bytes({
        "allure-results/case-result.json": b'{"status":"passed"}',
        "results/stats_stats.csv": b"Name,Request Count\nAggregated,3\n",
    })


def _llm_evidence():
    return _evidence_bytes({
        f"outputs/{SCENARIO}/parallel_1/summary.json": b'{"requests":2}',
        f"outputs/{SCENARIO}/parallel_1/benchmark_data.db": b"sqlite-fixture",
    })


class _Stream:
    def __init__(self, data):
        self._io = io.BytesIO(data)
        self.channel = self

    def read(self, size=-1):
        # 用于断言服务不会无参数 read 全部远端输出。
        if size == -1:
            raise AssertionError("禁止无界 stdout.read")
        return self._io.read(size)

    def readline(self, size=-1):
        if size == -1:
            raise AssertionError("禁止无界 stdout.readline")
        return self._io.readline(size)


class _CompletedStream(_Stream):
    def __init__(self, data, rc):
        super().__init__(data)
        self.rc = rc

    def recv_exit_status(self):
        return self.rc


class _ExecutionChannel:
    def __init__(self, client, data, rc):
        self.client = client
        self.stdout = _Stream(data)
        self.rc = rc
        self.closed = False

    def exec_command(self, command):
        self.client.commands.append(("execute", command))

    def makefile(self, _mode):
        return self.stdout

    def exit_status_ready(self):
        return True

    def recv_exit_status(self):
        return self.rc

    def close(self):
        self.closed = True


class _Sftp:
    def __init__(self, client):
        self.client = client
        self.closed = False

    def put(self, local, remote):
        self.client.puts.append((local, remote))
        self.client.remote_files[remote] = Path(local).read_bytes()

    def chmod(self, remote, mode):
        self.client.chmods.append((remote, mode))

    def get(self, remote, local):
        self.client.gets.append((remote, local))
        if remote in self.client.remote_files:
            data = self.client.remote_files[remote]
        elif remote.endswith("/evidence.tar.gz"):
            data = self.client.evidence_archive
        elif remote.endswith("/evidence.manifest.json"):
            data = self.client.evidence_manifest
        else:
            raise FileNotFoundError(remote)
        Path(local).write_bytes(data)

    def close(self):
        self.closed = True


class _Client:
    def __init__(self, stdout, rc, evidence):
        self.stdout = stdout
        self.rc = rc
        self.commands = []
        self.puts = []
        self.gets = []
        self.chmods = []
        self.remote_files = {}
        archive, manifest = evidence
        self.evidence_archive = archive
        self.evidence_manifest = manifest
        self.closed = False

    def exec_command(self, command, timeout=None):
        self.commands.append(("control", command))
        return None, _CompletedStream(b"", 0), _CompletedStream(b"", 0)

    def get_transport(self):
        return self

    def open_session(self, timeout=None):
        return _ExecutionChannel(self, self.stdout, self.rc)

    def open_sftp(self):
        return _Sftp(self)

    def close(self):
        self.closed = True


def _install_fake(monkeypatch, client):
    monkeypatch.setattr(perf_ssh, "_connect", lambda _worker: client)


def _locust_stdout(payload=None):
    output = "4321\n" + "离线启动日志\n"
    if payload is not None:
        output += perf_ssh.RESULT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n"
    return output.encode("utf-8")


@pytest.mark.asyncio
async def test_business_collect_runs_remote_and_restores_new_evidence(monkeypatch, tmp_path, caplog):
    rel, script = _scene(tmp_path, monkeypatch, "business")
    client = _Client(_locust_stdout(_business_payload()), 0, _business_evidence())
    _install_fake(monkeypatch, client)
    live, cfg = _Live(), _config()
    with caplog.at_level("INFO"):
        metrics, error = await perf_ssh.collect_remote_child(
            RUN, live, _worker(), "business", rel, cfg, PROJECT, SCENARIO,
        )
    assert error is None
    assert metrics["engine"] == "locust" and metrics["total_requests"] == 3
    assert metrics["remote_execution"]["worker"] == cfg["worker"]
    assert "password" not in cfg["worker"] and "ssh_key_path" not in cfg["worker"]
    assert "TOP-SECRET-DO-NOT-LOG" not in caplog.text
    assert (script.parent / "results" / RUN / "stats_stats.csv").is_file()
    from deeptutor.testlab_backend.services import allure_report
    allure = allure_report.run_results_dir(PROJECT, RUN, "perftest", "business")
    assert (allure / "case-result.json").is_file()
    commands = [command for _kind, command in client.commands]
    preflight = next(command for command in commands if "import locust, pytest" in command)
    assert "-c 'import locust, pytest'" in preflight
    start = next(command for kind, command in client.commands if kind == "execute")
    assert "setsid /bin/sh -c" in start and "cd /opt/deeptutor/deeptutor_execution/" in start
    assert "exec env PYTHONUNBUFFERED=1 EVALSCOPE_OUTPUT_DIR=" in start
    assert "exec PYTHONUNBUFFERED=1" not in start
    assert shlex.quote(perf_ssh.DEFAULT_PYTHON) in start
    assert all("pkill" not in command for command in commands)
    assert all("sudo" not in command for command in commands)
    assert (Path(client.puts[0][0])).name == "bundle.tar.gz"
    assert live.proc is None and client.closed


@pytest.mark.asyncio
async def test_non_root_sudo_upload_download_start_and_cancel_share_identity(monkeypatch, tmp_path):
    worker = _worker(username="jstoken")
    client = _Client(_locust_stdout(_llm_payload()), 0, _llm_evidence())
    model_input = type("Input", (), {"write": lambda self, data: self.channel.shutdown_write(),
                                     "flush": lambda self: None, "channel": type("Channel", (), {"shutdown_write": lambda self: None})()})()
    def execute(command, timeout=None):
        client.commands.append(("control", command))
        return model_input, _CompletedStream(b'{"model_list_verified":true}', 0), _CompletedStream(b"", 0)
    client.exec_command = execute
    monkeypatch.setattr(client, "_deeptutor_username", worker.username, raising=False)
    _install_fake(monkeypatch, client)
    rel, _script = _scene(tmp_path, monkeypatch, "llm")
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), worker, "llm", rel, _config("llm", model="Deepseek-V4.1-Flash"), PROJECT, SCENARIO,
    )
    assert error is None and metrics["total_requests"] == 2
    commands = [command for _kind, command in client.commands]
    assert any("mkdir -p /opt/deeptutor" in command and "sudo -n" in command for command in commands)
    assert client.puts[0][1].startswith("/tmp/deeptutor-input/jstoken/")
    assert any("chown -R jstoken /opt/deeptutor/deeptutor_execution/" in command
               and "本次运行" not in command and "sudo -n" in command for command in commands)
    remote_dir = metrics["remote_execution"]["remote_dir"]
    assert remote_dir.startswith("/opt/deeptutor/deeptutor_execution/PR-1/PS-001/")
    assert metrics["remote_execution"]["run_uuid"] in remote_dir
    assert [remote for remote, _local in client.gets] == [
        remote_dir + "/evidence.tar.gz", remote_dir + "/evidence.manifest.json",
    ]
    assert any("/opt/deeptutor/venv/bin/python" in command and "import evalscope" in command
               for command in commands)
    assert any("EVALSCOPE_OUTPUT_DIR=" in command for command in commands)
    channel = type("Channel", (), {"exit_status_ready": lambda self: False})()
    process = perf_ssh._ChannelRemoteProcess(client, channel, _Stream(b""), 4321, worker)
    process.terminate()
    assert "sudo -n" in client.commands[-1][1] and "kill -TERM -- -4321" in client.commands[-1][1]


def test_remote_model_precheck_rejects_unknown_model_or_unsafe_tier_before_ssh(monkeypatch):
    monkeypatch.setattr(perf_ssh, "_connect", lambda _worker: pytest.fail("不得连接"))
    for cfg in (
        _config("llm", model="unsupported-model"),
        _config("llm", model="Kimi-K3", concurrency=129),
        _config("llm", model="Kimi-K3", concurrency=1, sweep_tiers=[1, 129]),
    ):
        with pytest.raises(perf_ssh.RemoteExecutionError):
            asyncio.run(perf_ssh.precheck_llm_target(_worker(), cfg))


def test_model_family_limits_accept_gateway_specific_case_but_not_exact_unknown(monkeypatch):
    # 限额按模型族复用；网关清单仍由远端 Python 脚本逐字校验，绝不模糊放行。
    cfg = {"model": "deepseek-v4.1-flash", "concurrency": 1}
    from deeptutor.testlab_backend.config.settings import settings
    import importlib.util
    spec = importlib.util.spec_from_file_location("offline_creds", perf_ssh.Path(settings.perf_workspace_root) / "creds.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    key = next(key for key, value in module.MODEL_IDS.items() if value.casefold() == cfg["model"].casefold())
    assert key == "DS" and module.CONC_LIMITS[key]
    assert cfg["model"] not in module.MODEL_IDS.values()


@pytest.mark.asyncio
async def test_remote_model_precheck_secret_only_goes_to_stdin(monkeypatch):
    cfg = _config("llm", model="Deepseek-V4.1-Flash", api_key="TOP-SECRET-STDIN-ONLY")

    class Input:
        def __init__(self, channel): self.channel, self.data = channel, b""
        def write(self, data): self.data += data
        def flush(self): pass

    channel = type("Channel", (), {"shutdown_write": lambda self: None})()
    input_stream = Input(channel)
    client = _Client(b'{"model_list_verified":true}', 0, (b"", b""))
    client.stdin = input_stream
    def execute(command, timeout=None):
        client.commands.append(("control", command))
        return input_stream, _CompletedStream(b'{"model_list_verified":true}', 0), _CompletedStream(b"", 0)
    client.exec_command = execute
    _install_fake(monkeypatch, client)
    result = await perf_ssh.precheck_llm_target(_worker(username="jstoken"), cfg)
    assert result["model_list_verified"]
    assert cfg["api_key"] not in client.commands[0][1]
    assert cfg["model"] not in client.commands[0][1]
    assert json.loads(input_stream.data.decode())["key"] == cfg["api_key"]


@pytest.mark.asyncio
async def test_llm_collect_rewrites_dataset_and_uses_only_evalscope_evidence_root(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "llm", dataset=True)
    client = _Client((_locust_stdout(_llm_payload())), 0, _llm_evidence())
    _install_fake(monkeypatch, client)
    cfg = _config("llm", dataset_path=str(perf_script.script_abspath(rel).with_name("dataset_prompts.txt")))
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "llm", rel, cfg, PROJECT, SCENARIO,
    )
    assert error is None
    assert metrics["engine"] == "evalscope" and metrics["total_requests"] == 2
    run_uuid = metrics["remote_execution"]["run_uuid"]
    assert cfg["dataset_path"].endswith(f"/{run_uuid}/dataset_prompts.txt")
    _uploaded_path, remote_path = client.puts[0]
    with tarfile.open(fileobj=io.BytesIO(client.remote_files[remote_path]), mode="r:gz") as bundle:
        remote_script = bundle.extractfile("perf_test.py").read().decode("utf-8")
        names = bundle.getnames()
    tree = ast.parse(remote_script)
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                      and isinstance(node.targets[0], ast.Name)
                      and node.targets[0].id == "CONFIG")
    remote_config = json.loads(ast.literal_eval(assignment.value.args[0]))
    assert remote_config["dataset_path"] == cfg["dataset_path"]
    assert names == ["dataset_prompts.txt", "files.sha256.json", "manifest.json", "perf_test.py"]
    restored = tmp_path / "perftest_evalscope" / PROJECT / SCENARIO / RUN / "outputs" / SCENARIO
    assert (restored / "parallel_1" / "summary.json").is_file()
    assert not (tmp_path / "perftest_llm" / PROJECT / SCENARIO / "results").exists()


@pytest.mark.asyncio
async def test_llm_threshold_failure_restores_evidence_and_returns_real_metrics(monkeypatch, tmp_path):
    rel, script = _scene(tmp_path, monkeypatch, "llm")
    thresholds = {"p95_ms_max": 1}
    payload = perf_evalscope.render_llm_script(
        SCENARIO, "离线阈值场景", _config("llm"), thresholds,
    )
    script.write_text(payload, encoding="utf-8")
    reasons = perf_evalscope.evaluate_thresholds(_llm_payload(), thresholds)
    assert reasons == ["P95 时延 300.0ms > 阈值 1.0ms"]
    client = _Client(_locust_stdout(_llm_payload()), 2, _llm_evidence())
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "llm", rel, _config("llm"), PROJECT, SCENARIO,
    )
    assert error is None
    assert metrics["total_requests"] == 2
    assert metrics["aborted_by_thresholds"] == reasons
    assert metrics["remote_execution"]["remote_exit_code"] == 2
    assert metrics["remote_execution"]["thresholds_passed"] is False
    assert len(client.gets) == 2
    restored = tmp_path / "perftest_evalscope" / PROJECT / SCENARIO / RUN
    assert (restored / "outputs" / SCENARIO / "parallel_1" / "benchmark_data.db").is_file()


@pytest.mark.asyncio
async def test_llm_nonzero_execution_failure_does_not_restore_success_claim(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "llm")
    client = _Client(_locust_stdout(_llm_payload()), 1, _llm_evidence())
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "llm", rel, _config("llm"), PROJECT, SCENARIO,
    )
    assert metrics is None and "远端执行失败(exit=1)" in error
    assert client.gets == []


@pytest.mark.asyncio
async def test_remote_nonzero_error_keeps_terminal_stderr_in_run_detail(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "llm")
    output = "4321\n/bin/sh: 1: exec: PYTHONUNBUFFERED=1: not found\n"
    client = _Client(output.encode("utf-8"), 127, _llm_evidence())
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "llm", rel, _config("llm"), PROJECT, SCENARIO,
    )
    assert metrics is None
    assert "exit=127" in error and "PYTHONUNBUFFERED=1: not found" in error
    assert client.gets == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["no-result", "nonzero", "zero", "wrong-engine", "bad-count"])
async def test_exit_zero_and_result_lines_cannot_hide_invalid_business_results(
    monkeypatch, tmp_path, failure,
):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    payload, rc = _business_payload(), 0
    if failure == "no-result":
        payload = None
    elif failure == "nonzero":
        rc = 7
    elif failure == "zero":
        payload = _business_payload(total_requests=0, success=0, failed=0, error_rate=0)
    elif failure == "wrong-engine":
        payload = _business_payload(engine="evalscope")
    elif failure == "bad-count":
        payload = _business_payload(success=3)
    client = _Client(_locust_stdout(payload), rc, _business_evidence())
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN + failure, _Live(), _worker(), "business", rel, _config(), PROJECT, SCENARIO,
    )
    assert metrics is None and error
    assert client.gets == []  # 结果不可信时不得拉回并宣称一组正常证据。


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["allure", "stats"])
async def test_incomplete_business_evidence_is_error_not_success(monkeypatch, tmp_path, missing):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    archive, manifest = _business_evidence()
    if missing == "allure":
        archive, manifest = _evidence_bytes({"results/stats_stats.csv": b"csv"})
    else:
        archive, manifest = _evidence_bytes({"allure-results/case-result.json": b"{}"})
    client = _Client(_locust_stdout(_business_payload()), 0, (archive, manifest))
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN + missing, _Live(), _worker(), "business", rel, _config(), PROJECT, SCENARIO,
    )
    assert metrics is None and "证据" in error


@pytest.mark.asyncio
async def test_existing_allure_is_never_deleted_or_overwritten(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    from deeptutor.testlab_backend.services import allure_report
    existing = allure_report.run_results_dir(PROJECT, RUN, "perftest", "business") / "case-result.json"
    existing.parent.mkdir(parents=True)
    existing.write_text("historical-original", encoding="utf-8")
    client = _Client(_locust_stdout(_business_payload()), 0, _business_evidence())
    _install_fake(monkeypatch, client)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "business", rel, _config(), PROJECT, SCENARIO,
    )
    assert metrics is None and "拒绝覆盖" in error
    assert existing.read_text(encoding="utf-8") == "historical-original"


@pytest.mark.asyncio
async def test_cross_category_script_is_rejected_before_ssh(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    monkeypatch.setattr(perf_ssh, "_connect", lambda _worker: pytest.fail("不得建立 SSH"))
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "llm", rel, _config("llm"), PROJECT, SCENARIO,
    )
    assert metrics is None and "类别不一致" in error


@pytest.mark.asyncio
async def test_arbitrary_root_and_path_components_are_locked_before_ssh():
    with pytest.raises(perf_ssh.RemoteExecutionError, match="remote_root"):
        perf_ssh.RemoteWorkerConfig(PROJECT, SCENARIO, RUN, "llm", remote_root="/tmp/browser-root")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="python_executable"):
        perf_ssh.RemoteWorkerConfig(PROJECT, SCENARIO, RUN, "llm", python_executable="/bin/sh")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="project_identifier"):
        perf_ssh.RemoteWorkerConfig("../escape", SCENARIO, RUN, "llm")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="类别"):
        perf_ssh.RemoteWorkerConfig(PROJECT, SCENARIO, RUN, "agent")


def test_input_archive_has_real_sha_and_only_allowed_scripts(monkeypatch, tmp_path):
    rel, script = _scene(tmp_path, monkeypatch, "business")
    config = perf_ssh.RemoteWorkerConfig(PROJECT, SCENARIO, RUN, "business")
    archive = tmp_path / "bundle.tar.gz"
    configured = _config()
    digest = perf_ssh._build_upload_archive(archive, script, "business", configured, config)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    with tarfile.open(archive, "r:gz") as bundle:
        names = set(bundle.getnames())
        hashes = json.load(bundle.extractfile("files.sha256.json"))
        manifest = json.load(bundle.extractfile("manifest.json"))
        for name, expected in hashes.items():
            assert hashlib.sha256(bundle.extractfile(name).read()).hexdigest() == expected
    assert names == {"perf_test.py", "locustfile.py", "manifest.json", "files.sha256.json"}
    assert {entry["path"] for entry in manifest["files"]} == {"perf_test.py", "locustfile.py"}
    assert "results/stats.csv" not in names


def test_input_size_count_symlink_and_non_script_rules_are_real(monkeypatch, tmp_path):
    rel, script = _scene(tmp_path, monkeypatch, "business")
    config = perf_ssh.RemoteWorkerConfig(PROJECT, SCENARIO, RUN, "business")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="script_path"):
        perf_ssh._validated_script(rel.replace("perf_test.py", "other.py"), "business", PROJECT, SCENARIO)
    script.write_bytes(b"\xff\xfe\x00not-a-python-script")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="artifact"):
        perf_ssh._build_upload_archive(tmp_path / "binary.tar.gz", script, "business", _config(), config)
    script.write_text("print('offline fixture')\n", encoding="utf-8")
    monkeypatch.setattr(perf_ssh, "MAX_TEXT_BYTES", 16)
    with pytest.raises(perf_ssh.RemoteExecutionError, match="10MiB"):
        perf_ssh._build_upload_archive(tmp_path / "large.tar.gz", script, "business", _config(), config)
    monkeypatch.setattr(perf_ssh, "MAX_TEXT_BYTES", 1024 * 1024)
    monkeypatch.setattr(perf_ssh, "MAX_INPUT_FILES", 2)
    with pytest.raises(perf_ssh.RemoteExecutionError, match="8 文件"):
        perf_ssh._build_upload_archive(tmp_path / "count.tar.gz", script, "business", _config(), config)
    symlink = script.parent / "linked.py"
    try:
        symlink.symlink_to(script)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前平台不能创建 symlink: {exc}")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="符号链接"):
        perf_ssh._regular_file(symlink, "linked.py")


def test_fragmented_utf8_and_split_result_line_are_decoded_without_full_read():
    raw = ("日志α\n" + perf_ssh.RESULT_PREFIX + json.dumps(_business_payload(), ensure_ascii=False) + "\n").encode("utf-8")
    # BytesIO.readline 自身可能一次读完；此流强制按任意 byte fragment 切分，包括多字节字符内部。
    class Fragments:
        def __init__(self, data):
            self.fragments = [data[index:index + 3] for index in range(0, len(data), 3)]
        def readline(self, _size):
            return self.fragments.pop(0) if self.fragments else b""
        def read(self, _size):
            raise AssertionError("line pump 不应改用 full read")
    process = SimpleNamespace(stdout=Fragments(raw), wait=lambda: 0)
    live = _Live()
    payload, rc = perf_ssh._pump_lines(process, live, perf_ssh.RESULT_PREFIX)
    assert rc == 0 and payload["metrics"]["total_requests"] == 3
    assert list(live.tail_lines) == ["日志α"]


@pytest.mark.asyncio
async def test_cancel_uses_term_then_exact_negative_pgid_kill_never_wildcard():
    commands = []

    class HangingProcess:
        pid = 24680
        returncode = None
        killed = False
        waited = False
        def poll(self):
            return -9 if self.killed else None
        def terminate(self):
            commands.append("TERM")
        def kill(self):
            commands.append("KILL")
            self.killed = True
        def wait(self, timeout=None):
            if not self.waited:
                self.waited = True
                raise subprocess.TimeoutExpired("mock", timeout)
            self.returncode = -9
            return -9

    process = HangingProcess()
    await perf_ssh.cancel_process(process, grace_seconds=0.01)
    assert commands == ["TERM", "KILL"]


@pytest.mark.asyncio
async def test_channel_control_targets_exact_process_group():
    class Channel:
        def exit_status_ready(self):
            return False
        def recv_exit_status(self):
            return 0
    class Client:
        def __init__(self):
            self.commands = []
        def exec_command(self, command, timeout=None):
            self.commands.append(command)
            stream = _CompletedStream(b"", 0)
            return None, stream, _CompletedStream(b"", 0)
    client = Client()
    process = perf_ssh._ChannelRemoteProcess(client, Channel(), _Stream(b""), 31415)
    process.terminate()
    assert client.commands == ["kill -TERM -- -31415"]
    assert all("pkill" not in command for command in client.commands)
    process.returncode = 0
    process.kill()
    assert len(client.commands) == 1


@pytest.mark.asyncio
async def test_missing_pid_returns_instead_of_faking_cancellation():
    process = SimpleNamespace(pid=None, poll=lambda: None)
    with pytest.raises(perf_ssh.RemoteExecutionError, match="PID 未登记"):
        await perf_ssh.cancel_process(process)


@pytest.mark.asyncio
async def test_broken_result_line_terminates_still_running_process(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    client = _Client(b"4321\nPERF_RESULT_JSON::{broken\n", 0, _business_evidence())
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(perf_ssh._ChannelRemoteProcess, "poll", lambda _self: None)
    cancelled = AsyncMock()
    monkeypatch.setattr(perf_ssh, "cancel_process", cancelled)
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "business", rel, _config(), PROJECT, SCENARIO,
    )
    assert metrics is None and "结果行 JSON" in error
    cancelled.assert_awaited_once()


@pytest.mark.asyncio
async def test_wall_estimate_is_not_a_runtime_kill_or_local_fallback(monkeypatch, tmp_path):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    client = _Client(_locust_stdout(_business_payload()), 0, _business_evidence())
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(perf_ssh, "_wall_cap", lambda _cfg: 0)
    cancelled = AsyncMock()
    monkeypatch.setattr(perf_ssh, "cancel_process", cancelled)
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("禁止本地压测回退"))
    metrics, error = await perf_ssh.collect_remote_child(
        RUN, _Live(), _worker(), "business", rel, _config(), PROJECT, SCENARIO,
    )
    assert error is None and metrics["engine"] == "locust"
    cancelled.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_error_redacts_secret_and_does_not_run_locally(monkeypatch, tmp_path, caplog):
    rel, _script = _scene(tmp_path, monkeypatch, "business")
    worker = _worker()
    def denied(_worker):
        raise RuntimeError("mock connection failed for " + worker.password)
    monkeypatch.setattr(perf_ssh, "_connect", denied)
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("禁止本地压测回退"))
    with caplog.at_level("WARNING"):
        metrics, error = await perf_ssh.collect_remote_child(
            RUN, _Live(), worker, "business", rel, _config(), PROJECT, SCENARIO,
        )
    assert metrics is None and "mock connection failed" in error
    assert worker.password not in error and worker.password not in caplog.text


@pytest.mark.asyncio
async def test_worker_runtime_separates_boolean_summary_from_dependency_details(monkeypatch):
    client = _Client(b"", 0, (b"", b""))
    _install_fake(monkeypatch, client)
    result = await perf_ssh.test_worker_runtime(_worker())
    assert result["success"] is True
    assert result["ready"] == {"llm": True, "business": True}
    assert result["dependencies"]["llm"] == {"available": True, "error": None}
    assert result["dependencies"]["business"] == {"available": True, "error": None}
    assert len([command for _kind, command in client.commands]) == 2
    assert client.closed


@pytest.mark.asyncio
async def test_worker_runtime_preserves_partial_categories_and_not_ready(monkeypatch):
    client = _Client(b"", 0, (b"", b""))
    _install_fake(monkeypatch, client)
    commands = iter((_CompletedStream(b"", 0), _CompletedStream(b"No module locust", 1)))

    def execute(command, timeout=None):
        client.commands.append(("control", command))
        stream = next(commands)
        return None, stream, stream

    client.exec_command = execute
    result = await perf_ssh.test_worker_runtime(_worker())
    assert result["success"] is True
    assert result["ready"] == {"llm": True, "business": False}
    assert result["dependencies"]["llm"]["available"] is True
    assert result["dependencies"]["business"]["available"] is False
    assert "No module locust" in result["dependencies"]["business"]["error"]


def test_large_control_output_is_fully_consumed_but_memory_is_bounded():
    raw = (b"0123456789abcdef" * 4096) + b"LAST"
    stream = _Stream(raw)
    result = perf_ssh._read_bounded(stream, limit=1024)
    assert len(result) == 1024 and result == raw[:1024]
    assert stream.read(1) == b""


def test_remote_helper_sources_compile_without_executing_them():
    compile(perf_ssh._REMOTE_INSTALL, "<remote-install>", "exec")
    compile(perf_ssh._REMOTE_PACKAGE_EVIDENCE, "<remote-package-evidence>", "exec")


def test_evidence_rejects_traversal_extra_and_symlink_members(tmp_path):
    archive_path, manifest_path = tmp_path / "e.tar.gz", tmp_path / "manifest.json"
    for unsafe_name in ("../outside.json", "..\\outside.json", "C:/outside.json"):
        archive, manifest = _evidence_bytes({unsafe_name: b"bad"})
        archive_path.write_bytes(archive)
        manifest_path.write_bytes(manifest)
        with pytest.raises(perf_ssh.RemoteExecutionError, match="越界"):
            perf_ssh._verified_evidence(archive_path, manifest_path)

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as bundle:
        link = tarfile.TarInfo("outputs/PS-001/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        bundle.addfile(link)
    archive_path.write_bytes(archive_buffer.getvalue())
    manifest_path.write_text(json.dumps({"files": {
        "outputs/PS-001/link": {"size": 0, "sha256": hashlib.sha256(b"").hexdigest()},
    }}), encoding="utf-8")
    with pytest.raises(perf_ssh.RemoteExecutionError, match="链接"):
        perf_ssh._verified_evidence(archive_path, manifest_path)


def test_connect_uses_existing_compatible_policy_and_key_priority_without_network(monkeypatch):
    clients = []

    class ParamikoClient:
        def __init__(self):
            self.policy = None
            self.kwargs = None
            clients.append(self)
        def set_missing_host_key_policy(self, policy):
            self.policy = policy
        def connect(self, **kwargs):
            self.kwargs = kwargs

    class AutoAddPolicy:
        pass

    fake_module = SimpleNamespace(SSHClient=ParamikoClient, AutoAddPolicy=AutoAddPolicy)
    monkeypatch.setitem(sys.modules, "paramiko", fake_module)
    worker = _worker(ssh_key_path="C:/mock-only/id_never_read")
    returned = perf_ssh._connect(worker)
    assert returned is clients[0]
    assert isinstance(clients[0].policy, AutoAddPolicy)
    assert clients[0].kwargs == {
        "hostname": "worker.invalid", "port": 22, "username": "root", "timeout": 10,
        "key_filename": "C:/mock-only/id_never_read",
    }
    with pytest.raises(perf_ssh.RemoteExecutionError, match="有效凭据"):
        perf_ssh._connect(_worker(allow_write=False, password=None, ssh_key_path=None))
