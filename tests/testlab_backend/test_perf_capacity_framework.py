"""capacity_framework 融合契约；全部 fake SSH，无网络、无真实模型请求。"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.testlab_backend.services import (perf_capacity, perf_capacity_remote,
    perf_domains, perf_runner, perf_script, perf_ssh)

SECRET = "offline-only-secret-never-in-arguments"


def config(**changes):
    result = perf_capacity.default_config()
    result.update(model="Mock-Model", model_key="MOCK", base_url="http://model.invalid/v1",
                  expected_hostname="mock-load-generator", api_key=SECRET)
    result.update(changes)
    return result


def worker():
    return SimpleNamespace(id="1", identifier="IT-001", name="offline", host="worker.invalid",
                           port=22, username="root", password=None, ssh_key_path=None)


def test_config_is_strict_and_secret_never_enters_source_config_or_script():
    cfg = config()
    source = perf_capacity.source_config(cfg, "PS-001", "PFR-001")
    assert source["model_id"] == "Mock-Model" and source["runtime"]["mode"] == "openai_http"
    encoded = json.dumps(source)
    assert SECRET not in encoded and "api_key" not in encoded
    assert source["target"]["credential_env"] == "MODEL_GATEWAY_API_KEY"
    assert source["execution"]["operator_confirmation"] == perf_capacity.CONFIRMATION
    assert perf_capacity.mask(config())["api_key"] != SECRET
    for field, value in (("concurrency", 128), ("duration_seconds", 1800), ("sweep_tiers", [1, 2])):
        with pytest.raises(ValueError, match="旧引擎字段"):
            perf_capacity.normalize(config(**{field: value}))
    with pytest.raises(perf_runner.PerfConfigError, match="仅允许"):
        perf_runner.normalize_config("business", config(method="GET", url="http://business.invalid"))
    assert "scenario_type" in perf_capacity.script_text(SimpleNamespace(identifier="PS-001", config=cfg))


def test_real_source_config_can_be_validated_without_preparing_or_network(tmp_path):
    import subprocess
    import sys
    root = perf_domains.workspace_root_for_domain("llm") / "capacity_framework"
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps(perf_capacity.source_config(config(), "PS-001", "PFR-001")), encoding="utf-8")
    output = tmp_path / "results" / "PS-001" / "PFR-001"
    result = subprocess.run([sys.executable, str(root / "capacity.py"), "validate", "--config", str(input_path),
                            "--output-root", str(output)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["valid"] is True and body["no_requests_issued"] is True and body["mode"] == "openai_http"
    assert not output.exists()  # validate 并不 prepare，更不发校准和请求。


def test_deploy_bundle_executes_the_same_safe_installer_locally(tmp_path):
    import subprocess
    import sys
    archive = tmp_path / "capacity.tar.gz"
    digest = perf_capacity_remote._upload_archive(archive, config(), "PS-001", "PFR-001", "dataset")
    destination = tmp_path / "installed"
    destination.mkdir()
    result = subprocess.run([sys.executable, "-c", perf_capacity_remote._REMOTE_INSTALL, str(archive),
                            str(destination), digest], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    with tarfile.open(archive, "r:gz") as bundle:
        assert len(bundle.getmembers()) > 8
    assert (destination / "framework" / "capacity_kit" / "queue.py").is_file()
    assert SECRET not in (destination / "scenario_config.json").read_text(encoding="utf-8")


def test_agent_middleware_accept_only_original_capacity_shape():
    from deeptutor.testlab_backend.agents.perf.domain_registry import DomainExecutionMiddleware, DomainInputError
    gate = DomainExecutionMiddleware("llm")
    accepted = gate.check_values({"project_identifier": "PR-1", "scenario_config": config()}, "create_perf_scenario")
    assert accepted["category"] == "llm"
    with pytest.raises(DomainInputError, match="原产能框架"):
        gate.check_values({"project_identifier": "PR-1", "scenario_config": config(concurrency=32)}, "create_perf_scenario")
    with pytest.raises(DomainInputError, match="只允许大模型"):
        DomainExecutionMiddleware("business").check_values({"project_identifier": "PR-1", "scenario_config": config()}, "create_perf_scenario")
    with pytest.raises(DomainInputError, match="固定 SLO"):
        gate.check_values({"project_identifier": "PR-1", "scenario_config": config(), "thresholds": {"rps_min": 100}}, "create_perf_scenario")


def test_source_hash_unchanged_for_original_executor():
    source = Path("C:/Users/huawei/Desktop/llm-capacity-framework")
    target = perf_domains.workspace_root_for_domain("llm") / "capacity_framework"
    if not source.is_dir():
        pytest.skip("迁移源目录不在此环境")
    for relative in ("capacity.py", "capacity_kit/queue.py"):
        assert hashlib.sha256((target / relative).read_bytes()).digest() == hashlib.sha256((source / relative).read_bytes()).digest()
    # 本轮用户明确批准的扩展仅作用于计划生成器的自定义档位和IO，不改状态机、执行器。
    assert "def configured_tiers" in (target / "capacity_kit" / "contracts.py").read_text(encoding="utf-8")


class Stream:
    def __init__(self, raw, rc=0):
        self.raw = io.BytesIO(raw)
        self.channel = self
        self.rc = rc
    def read(self, amount):
        return self.raw.read(amount)
    def readline(self, amount):
        return self.raw.readline(amount)
    def recv_exit_status(self):
        return self.rc


class Stdin:
    def __init__(self, client): self.client = client
    def write(self, data): self.client.stdin += data
    def flush(self): pass


class Channel:
    def __init__(self, client):
        self.client = client
        self.stdout = Stream(b"8123\n" + json.dumps({"status": "terminal"}).encode() + b"\n")
        self.closed = False
    def exec_command(self, command): self.client.commands.append(("execute", command))
    def makefile(self, _mode): return self.stdout
    def makefile_wb(self): return Stdin(self.client)
    def exit_status_ready(self): return True
    def recv_exit_status(self): return 0
    def close(self): self.closed = True


class Sftp:
    def __init__(self, client): self.client = client
    def put(self, local, remote): self.client.remote_files[remote] = Path(local).read_bytes()
    def chmod(self, remote, mode): pass
    def get(self, remote, local):
        path = Path(local)
        if remote in self.client.remote_files: path.write_bytes(self.client.remote_files[remote])
        else: path.write_bytes(self.client.evidence["archive" if remote.endswith("tar.gz") else "manifest"])
    def close(self): pass


class Client:
    def __init__(self, evidence):
        self.commands, self.remote_files, self.stdin = [], {}, b""
        self.evidence = evidence
        self.closed = False
    def exec_command(self, command, timeout=None):
        self.commands.append(("control", command))
        return None, Stream(b""), Stream(b"")
    def get_transport(self): return self
    def open_session(self, timeout=None): return Channel(self)
    def open_sftp(self): return Sftp(self)
    def close(self): self.closed = True


def evidence():
    metrics = {"total_requests": 4, "successful_requests": 4, "failed_requests": 0,
               "error_rate_pct": 0, "request_throughput_per_s": 1.2, "latency_avg_ms": 30,
               "latency_p95_ms": 80, "ttft_avg_ms": 10, "ttft_p95_ms": 20, "tpot_avg_ms": 3,
               "raw_total_tpm": 600, "request_slo_goodput_total_tpm": 500,
               "complete_task_goodput_per_min": 2}
    sqlite = b"Synthetic offline SQLite placeholder; hash contract only"
    evidence_meta = {"audit_file": "c128_a0.sqlite", "audit_bytes": len(sqlite),
                     "audit_sha256": hashlib.sha256(sqlite).hexdigest()}
    report = {"schema": "llm-capacity-report/v1", "state_phase": "completed_boundary", "form": "dataset",
              "observations": [{"concurrency": 128, "attempt": 0, "metrics": metrics, "evidence": evidence_meta}],
              "summary": {}, "named_results": {}, "conclusion": {"capacity_limit_proven": False},
              "evidence_mode": "production_observed", "plan_sha256": "a" * 64, "limitations": []}
    root = "results/PS-001/PFR-001-S1-DATASET"
    files = {root + "/report.json": json.dumps(report).encode(),
             root + "/state.json": json.dumps({"phase": "completed_boundary"}).encode(),
             root + "/report.html": b"<html>original fixed report</html>",
             root + "/tiers/c128/attempt_0/c128_a0.sqlite": sqlite}
    records = {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name, data in files.items()}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return {"archive": buffer.getvalue(), "manifest": json.dumps({"version": 1, "files": records}).encode()}


class Live:
    def __init__(self):
        self.cancel_event = asyncio.Event()
        self.tail_lines = deque()
        self.proc = None
        self.exec_engine = "builtin"
    def append_tail(self, line): self.tail_lines.append(line)


@pytest.mark.asyncio
async def test_remote_uses_original_entry_stdin_secret_and_restores_evidence(monkeypatch, tmp_path):
    client = Client(evidence())
    monkeypatch.setattr(perf_ssh, "_connect", lambda _worker: client)
    framework_source = perf_domains.workspace_root_for_domain("llm") / "capacity_framework"
    monkeypatch.setattr(perf_capacity_remote, "_framework_root", lambda: framework_source)
    monkeypatch.setattr(perf_capacity, "evidence_root", lambda *_args: tmp_path / "llm" / "evidence")
    monkeypatch.setattr(perf_domains, "workspace_root_for_domain", lambda _domain: tmp_path / "llm")
    metrics, error = await perf_capacity_remote.collect_capacity_child(
        "PFR-001-S1", Live(), worker(), config(), "PR-1", "PS-001")
    assert error is None, error
    assert metrics["engine"] == "capacity_framework" and metrics["total_requests"] == 4
    assert metrics["capacity_limit_proven"] is False and metrics["capacity_tiers"][0]["concurrency"] == 128
    joined = "\n".join(command for _kind, command in client.commands)
    assert SECRET not in joined and "PERF_RESULT_JSON" not in joined and "setsid /bin/sh -c" in joined
    assert client.stdin == (SECRET + "\n").encode()
    uploaded = next(iter(client.remote_files.values()))
    with tarfile.open(fileobj=io.BytesIO(uploaded), mode="r:gz") as bundle:
        assert "framework/capacity_kit/queue.py" in bundle.getnames()
        payload = bundle.extractfile("scenario_config.json").read()
    assert SECRET not in payload.decode()
    assert client.closed


@pytest.mark.asyncio
async def test_missing_secret_stops_before_connection(monkeypatch):
    monkeypatch.setattr(perf_ssh, "_connect", lambda _worker: pytest.fail("不得连接压测机"))
    metrics, error = await perf_capacity_remote.collect_capacity_child(
        "PFR-001-S1", Live(), worker(), config(api_key=""), "PR-1", "PS-001")
    assert metrics is None and "未部署" in error


def test_cancel_targets_original_stop_cli_not_process_named_kill():
    client = Client(evidence())
    entry = "/root/perftest/deeptutor_execution/PR-1/PS-001/uuid/framework/capacity.py"
    plan = "/root/perftest/deeptutor_execution/PR-1/PS-001/uuid/results/PS-001/PFR-001/plan.json"
    channel = Channel(client)
    channel.exit_status_ready = lambda: False
    process = perf_capacity_remote._CapacityProcess(client, channel, Stream(b""), 456, plan=plan, entry=entry)
    process.terminate()
    command = client.commands[-1][1]
    assert "capacity.py stop --plan" in command and "pkill" not in command
    assert plan not in entry and "python" not in entry
    with pytest.raises(perf_ssh.RemoteExecutionError, match="未伪称已停止"):
        process.kill()
    assert len([entry for entry in client.commands if "capacity.py stop" in entry[1]]) == 1
