from argparse import Namespace
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from types import SimpleNamespace

import os
import subprocess
import sys

import pytest

from scripts import testlab_stack as stack
from deeptutor.runtime.standalone_runtime import SOURCE_BUILD_RECEIPT_NAME


@pytest.fixture(autouse=True)
def isolate_stack_paths(monkeypatch, tmp_path):
    monkeypatch.delenv("TESTLAB_SUPERVISED_WORKER", raising=False)
    monkeypatch.delenv("TESTLAB_SUPERVISED_MODE", raising=False)
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda _services: None)
    monkeypatch.setattr(stack, "RUN_DIR", tmp_path / "logs" / "pids")
    monkeypatch.setattr(stack, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(stack, "shared_chrome_enabled", lambda: False)
    monkeypatch.setattr(stack, "ensure_shared_chrome_cli", lambda: 0)


def test_browser_login_without_id_uses_project_env_without_touching_browser(monkeypatch):
    """The setup CLI accepts the workstation's plain ``python`` launcher."""
    monkeypatch.setenv("DEEPTUTOR_TESTLAB_BROWSER_LOGIN_ENV", "1")
    with (
        patch.object(stack, "ensure_shared_chrome_cli") as browser,
        patch.object(stack, "register_browserskill_instance") as register,
    ):
        assert stack.main(["browser-login"]) == 2
    browser.assert_not_called()
    register.assert_not_called()


def test_browser_login_reexecutes_project_dependencies_once():
    """Prove the advertised plain Python command enters the existing venv."""
    result = subprocess.run(
        [sys.executable, str(Path(stack.__file__).resolve()), "browser-login"],
        cwd=stack.REPO_ROOT,
        env=dict(os.environ, PYTHONPATH=""),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, check=False,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "--browser 必填" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert "No module named 'fastapi'" not in result.stdout + result.stderr


def test_entry_import_and_status_do_not_require_rich(tmp_path):
    script = stack.__file__
    code = """
import builtins, importlib.util, json
original_import = builtins.__import__
def reject_rich(name, *args, **kwargs):
    if name == 'rich' or name.startswith('rich.'):
        raise ModuleNotFoundError("No module named 'rich'")
    return original_import(name, *args, **kwargs)
builtins.__import__ = reject_rich
spec = importlib.util.spec_from_file_location('isolated_testlab_stack', %r)
module = importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name] = module
spec.loader.exec_module(module)
module.build_services = lambda _mode: []
module.shared_chrome_enabled = lambda: False
module.mcp_api = lambda *_args, **_kwargs: {'items': []}
assert module.main(['status']) == 0
print('IMPORT_AND_STATUS_OK')
""" % script

    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
        env=dict(os.environ, PYTHONPATH=str(stack.REPO_ROOT)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "IMPORT_AND_STATUS_OK" in result.stdout


def make_web_build(tmp_path, dist_dir=".next-build"): 
    root = tmp_path / "web" / dist_dir
    server = root / "standalone" / "server.js"
    server.parent.mkdir(parents=True, exist_ok=True)
    server.write_text("// isolated production bundle", encoding="utf-8")
    static = root / "standalone" / dist_dir / "static"
    static.mkdir(parents=True, exist_ok=True)
    (static / "client.js").write_text("// browser assets", encoding="utf-8")
    (root / "BUILD_ID").write_text("build-1", encoding="utf-8")
    (root / SOURCE_BUILD_RECEIPT_NAME).write_text(
        json.dumps({"fingerprint": "a" * 64}), encoding="utf-8",
    )
    return server


def fake_npm(tmp_path):
    """An isolated npm that lets the real project builder create its marker."""
    script = tmp_path / "fake_npm.py"
    calls = tmp_path / "npm-calls.log"
    script.write_text(
        "from pathlib import Path\n"
        "import os, sys\n"
        f"with Path({str(calls)!r}).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "dist = Path.cwd() / os.environ['DEEPTUTOR_NEXT_DIST_DIR']\n"
        "(dist / 'standalone' / dist.name / 'static').mkdir(parents=True, exist_ok=True)\n"
        "(dist / 'standalone' / 'server.js').write_text('// isolated', encoding='utf-8')\n"
        "(dist / 'standalone' / dist.name / 'static' / 'client.js').write_text('// asset')\n"
        "(dist / 'BUILD_ID').write_text('isolated-build', encoding='utf-8')\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        npm = tmp_path / "fake-npm.cmd"
        npm.write_text(
            f'@"{sys.executable}" "{script}" %*\r\n@exit /b %errorlevel%\r\n',
            encoding="ascii",
        )
    else:
        npm = tmp_path / "fake-npm"
        npm.write_text(f'#!{sys.executable}\nexec(open({str(script)!r}).read())\n')
        npm.chmod(0o755)
    return str(npm), calls


def start_args(**overrides):
    values = dict(
        web_mode="start",
        only=None,
        action="start",
        foreground=False,
        mcp=True,
    )
    values.update(overrides)
    return Namespace(**values)


def test_frontend_command_is_read_only_and_start_copies_before_spawn(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPTUTOR_NEXT_DIST_DIR", raising=False)
    (tmp_path / "web" / "package.json").parent.mkdir(parents=True)
    (tmp_path / "web" / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "web" / "next-env.d.ts").write_text("// original", encoding="utf-8")
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack.shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(
        stack, "source_frontend_settings", lambda _home: ("http://127.0.0.1:8200", False)
    )
    server = make_web_build(tmp_path)
    runtime_server = tmp_path / "web" / ".next-web" / "server.js"

    assert Path(stack._web_command("start")[-1]) == runtime_server
    web = next(service for service in stack.build_services("start") if service.port == 3782)
    assert web.extra_env == {"PORT": "3782", "HOSTNAME": "127.0.0.1", "BACKEND_PORT": "8200"}
    assert web.cwd == runtime_server.parent
    assert runtime_server != server
    assert not runtime_server.exists()

    healthy_ports = set()
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in healthy_ports)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "spawn", lambda _service: 2468)
    monkeypatch.setattr(stack, "wait_healthy", lambda service, *_args: healthy_ports.add(service.port) or True)
    source = tmp_path / "web"
    (source / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(stack, "ensure_mcps", lambda **_kwargs: True)
    monkeypatch.setattr(stack, "_ensure_web_dependencies", lambda *_args: None)
    monkeypatch.setattr(stack, "_run_web_build", lambda *_args, **_kwargs: None)
    assert stack.cmd_start(start_args()) == 0
    assert runtime_server.is_file()
    assert (runtime_server.parent / ".next-build" / "static" / "client.js").is_file()
    healthy_ports.clear()
    monkeypatch.setenv("DEEPTUTOR_NEXT_DIST_DIR", ".next-android-build")
    with patch.object(stack, "_run_web_build") as ensure_build:
        ensure_build.side_effect = lambda path, npm, **kwargs: make_web_build(
            path.parent, kwargs["dist_dir"]
        )
        assert Path(stack._web_command("start")[-1]) == runtime_server
        assert stack.cmd_start(start_args()) == 0
    assert ensure_build.call_args.kwargs["dist_dir"] == ".next-android-build"
    assert (runtime_server.parent / ".next-android-build" / "static" / "client.js").is_file()


def test_inspection_and_healthy_start_never_replace_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack, "RUN_DIR", tmp_path / "logs" / "pids")
    monkeypatch.setattr(stack, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    spawn = Mock()
    monkeypatch.setattr(stack, "spawn", spawn)
    monkeypatch.setattr(stack, "ensure_mcps", lambda **_kwargs: True)
    with patch.object(
        stack,
        "_prepare_web_runtime",
        side_effect=AssertionError("build/status/healthy start must not copy files"),
    ):
        stack._web_command("start")
        assert stack.cmd_start(start_args()) == 0
        assert stack.cmd_stop(Namespace(web_mode="start", only="3782")) == 0
    spawn.assert_not_called()
    assert not (tmp_path / "web" / ".next-web").exists()


def test_full_start_orders_backend_mcp_then_agents_and_web(monkeypatch):
    calls = []
    healthy_ports = set()

    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in healthy_ports)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "_prepare_web_runtime", lambda **_kwargs: calls.append(("build_web", 3782)))
    monkeypatch.setattr(stack, "ensure_mcps", lambda: calls.append(("mcp", True)) or True)
    monkeypatch.setattr(stack, "start_shared_chrome", lambda: healthy_ports.add(9222))
    monkeypatch.setattr(stack, "ensure_shared_chrome_cli", lambda: 0)

    def spawn(service):
        calls.append(("spawn", service.port))
        return 4100 + service.port

    def ready(service, _pid, _timeout):
        healthy_ports.add(service.port)
        return True

    monkeypatch.setattr(stack, "spawn", spawn)
    monkeypatch.setattr(stack, "wait_healthy", ready)
    monkeypatch.setattr(stack, "follow", lambda _services, _launched: 0)
    assert stack.cmd_start(start_args()) == 0
    milestones = [entry for entry in calls if entry[0] in {"spawn", "build_web", "mcp"}]
    assert milestones == [
        ("spawn", 8200), ("build_web", 3782), ("spawn", 3782),
        ("mcp", True), ("spawn", 2026), ("spawn", 2027), ("spawn", 2028),
    ]


def test_rag_uses_native_tool_never_legacy_fastmcp(monkeypatch):
    calls = []
    payload = {"items": [{
        "id": "rag", "slug": "rag", "enabled": True,
        "capability": "platform_kb", "process_alive": None,
        "transport": "streamable_http", "url": "http://127.0.0.1:8008/mcp",
        "command": "{python}", "args": ["retired-fastmcp.py"],
    }, {
        "id": "real", "slug": "real", "enabled": True,
        "transport": "streamable_http", "url": "http://127.0.0.1:8011/mcp",
        "process_alive": True,
    }]}

    def api(path, method="GET", timeout=30):
        calls.append((path, method))
        return payload if method == "GET" else (
            {"ok": True, "tools_count": 1, "capability": "platform_kb"}
            if path.endswith("rag/test")
            else {"ok": True, "tools_count": 4}
        )

    monkeypatch.setattr(stack, "mcp_api", api)
    assert stack.ensure_mcps() is True
    assert calls == [
        ("/api/v2/mcp-servers", "GET"),
        ("/api/v2/mcp-servers/rag/test", "POST"),
        ("/api/v2/mcp-servers/real/test", "POST"),
    ]


def test_missing_rag_capability_fails_closed_not_respawned(monkeypatch):
    payload = {"items": [{
        "id": "rag", "slug": "rag", "enabled": True, "process_alive": False,
        "transport": "streamable_http", "command": "obsolete",
    }]}
    monkeypatch.setattr(stack, "mcp_api", lambda *_args, **_kwargs: payload)
    assert stack.ensure_mcps() is False


def test_postgres_failure_precedes_any_service_or_mcp(monkeypatch):
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda _services: (_ for _ in ()).throw(
        stack.PostgresDependencyError("database unavailable")
    ))
    monkeypatch.setattr(stack, "health_ok", lambda _service: pytest.fail("must not trust backend health without PG"))
    monkeypatch.setattr(stack, "spawn", lambda _service: pytest.fail("must not spawn before PG"))
    monkeypatch.setattr(stack, "ensure_mcps", lambda: pytest.fail("must not orchestrate MCP before PG"))
    assert stack.cmd_start(start_args()) == 1


def test_restart_preflights_postgres_before_stopping_services(monkeypatch):
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda _services: (_ for _ in ()).throw(
        stack.PostgresDependencyError("database unavailable")
    ))
    monkeypatch.setattr(stack, "cmd_stop", lambda _args: pytest.fail("must preserve live services"))
    assert stack.cmd_restart(start_args(action="restart")) == 1


def test_mcp_failure_is_nonzero_and_does_not_start_agents(monkeypatch):
    healthy_ports = {8200, 3782}
    spawns = []
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in healthy_ports)
    monkeypatch.setattr(stack, "ensure_mcps", lambda **_kwargs: False)
    monkeypatch.setattr(stack, "spawn", lambda service: spawns.append(service.port) or 1)
    assert stack.cmd_start(start_args()) == 1
    assert spawns == []


def test_fresh_frontend_build_failure_does_not_start_agents(monkeypatch, tmp_path):
    healthy_ports = {8200}
    spawns = []
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in healthy_ports)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "_prepare_web_runtime", lambda **_kwargs: (_ for _ in ()).throw(SystemExit("npm failed")))
    monkeypatch.setattr(stack, "spawn", lambda service: spawns.append(service.port) or 1)
    monkeypatch.setattr(stack, "ensure_mcps", lambda **_kwargs: pytest.fail("must not orchestrate MCP after build failure"))
    assert stack.cmd_start(start_args()) == 1
    assert spawns == []


def test_prepare_web_builds_missing_artifact_and_reuses_cached_build(monkeypatch, tmp_path):
    source = tmp_path / "web"
    (source / "node_modules").mkdir(parents=True)
    (source / "package.json").write_text('{"scripts":{"build":"next build"}}', encoding="utf-8")
    (source / "package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack.shutil, "which", lambda name: name)
    monkeypatch.delenv("DEEPTUTOR_NEXT_DIST_DIR", raising=False)
    npm, calls = fake_npm(tmp_path)
    monkeypatch.setattr(stack.shutil, "which", lambda name: npm if name == "npm" else name)
    monkeypatch.setattr(stack, "source_frontend_settings", lambda _home: ("http://127.0.0.1:8200", False))
    project_root = Path(stack.__file__).resolve().parents[1]
    # The fixture home contains no application venv: only the interpreter
    # selection is redirected; the browser/API service ports remain untouched.
    import deeptutor.runtime.source_python as interpreter
    original_command = interpreter.source_python_command
    original_environment = interpreter.configure_source_runtime
    monkeypatch.setattr(
        stack, "source_python_command", lambda _home, args: original_command(project_root, args)
    )
    monkeypatch.setattr(
        stack, "configure_source_runtime", lambda env, _home: original_environment(env, project_root)
    )
    monkeypatch.setattr(stack, "_ensure_web_dependencies", lambda *_args: None)
    for _ in range(2):
        stack._prepare_web_runtime()
    assert calls.read_text(encoding="utf-8").splitlines() == ["run build"]
    assert (source / ".next-web" / "server.js").is_file()
    payload = json.loads(
        (source / ".next-build" / ".deeptutor-build.json").read_text()
    )
    assert len(payload["fingerprint"]) == 64


def test_build_failure_keeps_previous_runtime(monkeypatch, tmp_path):
    source = tmp_path / "web"
    make_web_build(tmp_path)
    stack.prepare_standalone_runtime(source)
    sentinel = source / ".next-web" / "old-sentinel"
    sentinel.write_text("last accepted build", encoding="utf-8")
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack.shutil, "which", lambda name: name)
    monkeypatch.setattr(stack, "_ensure_web_dependencies", lambda *_args: None)
    monkeypatch.setattr(
        stack, "_run_web_build",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("生产前端构建失败，退出码 1")),
    )
    with pytest.raises(RuntimeError, match="退出码 1"):
        stack._prepare_web_runtime()
    assert sentinel.read_text(encoding="utf-8") == "last accepted build"


def test_ensure_mcps_handles_local_remote_stdio_and_disabled(monkeypatch):
    calls = []
    payload = {"items": [
        {"id": "managed", "slug": "managed", "enabled": True, "process_alive": False, "transport": "sse", "url": "http://localhost/"},
        {"id": "running", "slug": "running", "enabled": True, "process_alive": True, "transport": "sse", "url": "http://localhost/"},
        {"id": "remote", "slug": "remote", "enabled": True, "process_alive": None, "transport": "streamable_http", "url": "https://host/mcp"},
        {"id": "stdio", "slug": "stdio", "enabled": True, "process_alive": None, "transport": "stdio", "command": "npx"},
        {"id": "off", "slug": "off", "enabled": False, "process_alive": False},
    ]}

    def api(path, method="GET", timeout=30):
        calls.append((path, method))
        if method == "GET":
            return payload
        if path.endswith("/start"):
            return {"ok": True, "alive": True, "pid": 1234}
        return {"ok": True, "tools_count": 3}

    monkeypatch.setattr(stack, "mcp_api", api)
    assert stack.ensure_mcps()
    assert calls == [
        ("/api/v2/mcp-servers", "GET"),
        ("/api/v2/mcp-servers/managed/start", "POST"),
        ("/api/v2/mcp-servers/managed/test", "POST"),
        ("/api/v2/mcp-servers/running/test", "POST"),
        ("/api/v2/mcp-servers/remote/test", "POST"),
        ("/api/v2/mcp-servers/stdio/test", "POST"),
    ]


def test_client_managed_mcp_verification_is_not_optional(monkeypatch):
    calls = []
    payload = {"items": [{
        "id": "remote", "slug": "external", "enabled": True, "process_alive": None,
        "transport": "streamable_http", "url": "https://host/mcp",
    }, {
        "id": "stdio", "slug": "stdio", "enabled": True, "process_alive": None,
        "transport": "stdio", "command": "npx",
    }, {
        "id": "bad", "slug": "invalid", "enabled": True, "process_alive": None,
        "transport": "streamable_http", "url": None,
    }]}
    monkeypatch.setattr(stack, "mcp_api", lambda path, method="GET", timeout=30: (
        payload if method == "GET" else {"ok": path.endswith("stdio/test"), "error": "auth required"}
    ))
    assert stack.ensure_mcps() is False


def test_registry_failure_returns_nonzero(monkeypatch):
    monkeypatch.setattr(stack, "mcp_api", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("registry unavailable")))
    assert stack.ensure_mcps() is False


def test_status_does_not_mutate_registry(monkeypatch):
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    items = [
        {"enabled": False, "slug": "disabled", "process_alive": False},
        {"enabled": True, "slug": "local", "process_alive": True, "transport": "sse", "url": "http://localhost/", "last_test_ok": True},
        {"enabled": True, "slug": "remote", "process_alive": None, "transport": "streamable_http", "url": "https://host", "last_test_ok": True},
    ]
    calls = []
    monkeypatch.setattr(stack, "mcp_api", lambda *_args, **_kwargs: calls.append(_args) or {"items": items})
    assert stack.cmd_status(start_args(action="status")) == 0
    assert calls == [("/api/v2/mcp-servers",)]


def test_parser_defaults_to_production_and_mcp():
    args = stack.build_parser().parse_args([])
    assert args.web_mode == "start"
    assert args.mcp is True


def service(tmp_path):
    return stack.Service(
        key="langgraph_worker_1", name="queue", port=2027, health_path="/ok",
        command=["D:/repo/.venv/Scripts/python.exe", "scripts/start_langgraph_worker.py", "2027"],
        cwd=tmp_path,
    )


def test_launcher_pid_record_binds_creation_time_and_refuses_reuse(monkeypatch, tmp_path):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "shared_browser_facts", lambda pid: {
        "pid": pid, "created_at": 1795058378.223,
    })
    stack.write_pid(svc, 9692, facts={"pid": 9692, "created_at": 1795058378.223})
    assert json.loads(svc.pid_file.read_text(encoding="utf-8"))["created_at"] == 1795058378.223
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    assert stack.pid_matches_service(svc, 9692) is True
    monkeypatch.setattr(stack, "shared_browser_facts", lambda pid: {
        "pid": pid, "created_at": 1795059999.0,
    })
    assert stack.pid_matches_service(svc, 9692) is False


def test_worker_pid_must_match_identity_and_port(monkeypatch, tmp_path):
    svc = service(tmp_path)
    monkeypatch.setattr(stack.os, "name", "nt")
    monkeypatch.setattr(stack, "IS_WINDOWS", False)
    monkeypatch.setattr(stack, "shared_browser_facts", lambda pid: {"created_at": 1})
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(stack, "process_command", lambda _pid: "python.exe another.py 9999")
    assert stack.pid_matches_service(svc, 777) is False
    monkeypatch.setattr(stack, "process_command", lambda _pid: (
        "D:/repo/.venv/Scripts/python.exe scripts/start_langgraph_worker.py 2027 extra"
    ))
    assert stack.pid_matches_service(svc, 777) is False

    monkeypatch.setattr(stack, "process_command", lambda _pid: "")
    assert stack.pid_matches_service(svc, 777) is None, "identity unavailable: fail closed"

    monkeypatch.setattr(__import__("builtins"), "Path", Path) if False else None
    monkeypatch.setattr(stack, "process_command", lambda _pid: (
        "D:/repo/.venv/Scripts/python.exe scripts/start_langgraph_worker.py 2027"
    ))
    assert stack.pid_matches_service(svc, 777) is True


def test_worker_foreground_never_escapes_job_and_cleans_own_record(tmp_path, monkeypatch):
    svc = service(tmp_path)
    proc = Mock(pid=1001, returncode=0)
    proc.wait.return_value = 0
    observed = {}
    real_spawn = stack.subprocess.Popen
    def foreground_only_spawn(command, **kwargs):
        if command == svc.command:
            observed.update(kwargs)
            return proc
        return real_spawn(command, **kwargs)
    monkeypatch.setattr(stack.subprocess, "Popen", foreground_only_spawn)
    facts = {"pid": proc.pid, "created_at": 1}
    with patch.object(stack, "LOG_DIR", tmp_path / "logs"), patch.object(
        stack, "RUN_DIR", tmp_path / "pids"
    ), patch.object(stack, "shared_browser_process_query", return_value=SimpleNamespace(
        error=None, facts=facts,
    )), patch.object(stack, "terminate") as terminate:
        assert stack.start_queue_worker(svc) == 0
    assert observed.get("creationflags", 0) == 0
    assert observed.get("start_new_session", False) is False
    assert proc.wait.call_count == 1
    assert terminate.call_count == 0
    assert not (tmp_path / "pids" / svc.pid_file.name).exists()


def test_worker_foreground_interrupt_terminates_only_owned_pid(tmp_path, monkeypatch):
    svc = service(tmp_path)
    proc = Mock(pid=1001, returncode=1)
    proc.wait.side_effect = KeyboardInterrupt()
    real_spawn = stack.subprocess.Popen
    monkeypatch.setattr(stack.subprocess, "Popen",
        lambda command, **kwargs: proc if command == svc.command else real_spawn(command, **kwargs))
    with patch.object(stack, "LOG_DIR", tmp_path / "logs"), patch.object(
        stack, "RUN_DIR", tmp_path / "pids"
    ), patch.object(stack, "shared_browser_process_query", return_value=SimpleNamespace(
        error=None, facts={"pid": proc.pid, "created_at": 1},
    )), patch.object(stack, "terminate", return_value=True) as terminate:
        assert stack.start_queue_worker(svc) == 0
    terminate.assert_called_once_with(svc, 1001)
    assert not (tmp_path / "pids" / svc.pid_file.name).exists()


def test_foreground_entry_cannot_target_shared_services(monkeypatch):
    args = start_args(web_mode="dev", only="2026")
    monkeypatch.setenv("TESTLAB_SUPERVISED_WORKER", "langgraph_worker_1")
    monkeypatch.setenv("TESTLAB_SUPERVISED_MODE", "foreground")
    monkeypatch.setattr(stack, "health_ok", lambda service: True)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: True)
    with patch.object(stack, "start_queue_worker") as start_worker:
        assert stack.cmd_start(args) == 3
    start_worker.assert_not_called()


def test_port_conflict_does_not_continue_to_agents(monkeypatch):
    spawns = []
    mcp_calls = []
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port == 2026)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: True)
    monkeypatch.setattr(stack, "_build_web_runtime", lambda: pytest.fail("port conflict blocks build"))
    monkeypatch.setattr(stack, "ensure_mcps", lambda **kwargs: mcp_calls.append(kwargs) or True)
    monkeypatch.setattr(stack, "spawn", lambda service: spawns.append(service.port) or 1)
    assert stack.cmd_start(start_args()) == 1
    assert spawns == []
    assert mcp_calls == []


def test_spawn_failure_does_not_continue_to_next_service(monkeypatch, tmp_path):
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "spawn", lambda _service: (_ for _ in ()).throw(OSError("cannot spawn")))
    monkeypatch.setattr(stack, "_prepare_web_runtime", lambda: pytest.fail("failed backend blocks web build"))
    monkeypatch.setattr(stack, "ensure_mcps", lambda **_kwargs: pytest.fail("failed backend blocks MCP"))
    assert stack.cmd_start(start_args()) == 1


def test_invalid_client_managed_mcp_fails_before_agent_start(monkeypatch):
    payload = {"items": [
        {"id": "bad", "slug": "bad", "enabled": True, "process_alive": None},
        {"id": "malformed", "enabled": True},
        "invalid",
    ]}
    monkeypatch.setattr(stack, "mcp_api", lambda *_args, **_kwargs: payload)
    assert stack.ensure_mcps() is False


def test_status_only_filter_does_not_touch_other_services(monkeypatch):
    seen = []
    monkeypatch.setattr(stack, "health_ok", lambda service: seen.append(service.port) or True)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "mcp_api", lambda *_args, **_kwargs: pytest.fail("status --only must skip MCP"))
    assert stack.cmd_status(start_args(action="status", only="3782")) == 0
    assert seen == [3782]


def test_legacy_wrapper_contract_remains_anchored_in_targeted_regression():
    """The tracked deletion predates this change; see the restoration test below."""
    assert stack.requested_service_names(["2026", "2027,2028"]) == [
        "2026", "2027", "2028",
    ]


def test_only_accepts_repeated_and_comma_separated_targets_without_unknowns():
    args = stack.build_parser().parse_args([
        "restart", "--only", "2026", "--only", "2027,langgraph_worker_2",
    ])
    services, explicit = stack.selected_services(args)
    assert explicit == {"langgraph_2026", "langgraph_worker_1", "langgraph_worker_2"}
    assert [service.key for service in services] == [
        "backend_8200", "langgraph_2026", "langgraph_worker_1", "langgraph_worker_2",
    ]
    _, stopped = stack.selected_services(
        start_args(action="stop", only="2026,2027,2028"), include_dependencies=False,
    )
    assert stopped == explicit


@pytest.mark.parametrize("selector", ["2027,not-a-service", ", ,", "2027,,bad"])
def test_unknown_or_empty_only_targets_fail_before_stop(monkeypatch, selector):
    monkeypatch.setattr(stack, "read_pid", lambda _service: pytest.fail(
        "an invalid selector must not read or stop any valid sibling",
    ))
    assert stack.cmd_stop(Namespace(web_mode="start", only=selector)) == 2


def test_default_windows_start_stays_with_the_original_orchestrator(monkeypatch):
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "cmd_start", lambda _args: 8)
    assert stack.main(["start", "--only", "2027"]) == 8
    assert stack.main(["start", "--foreground"]) == 8


def test_chrome_lock_is_scoped_to_chrome_lifecycle(monkeypatch):
    """One start verifies once, without holding Chrome's lock for foreground workers."""
    selected = Namespace(action="stop", only="2027", web_mode="start", mcp=False)
    monkeypatch.setattr(stack, "chrome_ownership_lock", lambda: pytest.fail(
        "Worker-only stop must not wait for a foreground Chrome mutex"
    ))
    monkeypatch.setattr(stack, "chrome_ownership_release", lambda: None)
    monkeypatch.setattr(stack, "cmd_stop_unlocked", lambda args: 0)
    assert stack.cmd_stop(selected) == 0

    calls = []
    monkeypatch.setattr(stack, "chrome_ownership_lock", lambda: calls.append("lock"))
    monkeypatch.setattr(stack, "selected_services", lambda _args: ([
        stack.Service("shared_chrome", "test Chrome", 9222, "/json/version")
    ], {"shared_chrome"}))
    monkeypatch.setattr(stack, "chrome_ownership_release", lambda: calls.append("release"))
    monkeypatch.setattr(stack, "shared_chrome_enabled", lambda: True)
    monkeypatch.setattr(stack, "start_shared_chrome", lambda: calls.append("verify") or 901)
    monkeypatch.setattr(stack, "ensure_shared_chrome_cli", lambda: calls.append("verify") or 901)
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    with patch.object(stack, "follow", return_value=0):
        assert stack.cmd_start(start_args(foreground=True, only="shared_chrome")) == 0
    assert calls == ["verify"]


def test_ordinary_start_does_not_reuse_legacy_langgraph_as_new_code(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "langgraph_2026")
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    monkeypatch.setattr(stack, "ensure_mcps", lambda: True)
    spawn = Mock()
    monkeypatch.setattr(stack, "spawn", spawn)
    monkeypatch.setattr(stack, "read_pid", lambda service: (_ for _ in ()).throw(
        RuntimeError("旧代需要核验")
    ) if service.key == svc.key else None)
    assert stack.cmd_start(start_args(action="start", only="2026")) == 1
    stack.spawn.assert_not_called()


def test_legacy_verification_requires_matching_command_listener_and_snapshot(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "langgraph_worker_1")
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "write_pid", Mock())
    monkeypatch.setattr(stack, "read_pid", lambda _service: 777)
    def legacy_record(_service):
        return {"pid": 777, "port": 2027, "cmd": svc.command}
    monkeypatch.setattr(stack, "read_pid_record", legacy_record)
    with (
        patch.object(stack, "shared_browser_process_query", return_value=SimpleNamespace(
            error=None, facts={"pid": 777, "created_at": 11, "command_line": subprocess.list2cmdline(svc.command)},
        )),
        patch.object(stack, "listening_pid", return_value=778),
        patch.object(stack, "health_ok", return_value=True),
    ):
        with pytest.raises(RuntimeError, match="不同"):
            stack.verify_legacy_process(svc)
        stack.write_pid.assert_not_called()
    with (
        patch.object(stack, "listening_pid", return_value=777),
        patch.object(stack, "shared_browser_process_query", return_value=SimpleNamespace(
            error=None, facts={"pid": 777, "created_at": 11, "command_line": subprocess.list2cmdline(svc.command)},
        )),
        patch.object(stack, "health_ok", return_value=True),
    ):
        assert stack.verify_legacy_process(svc) == 777
        stack.write_pid.assert_called_once()


def test_recordless_worker_adopts_only_listener_exact_command_and_health(monkeypatch):
    service = stack.Service(
        "langgraph_worker_1", "lg-worker :2027", 2027, "/ok",
        command=["python", "scripts/start_langgraph_worker.py", "2027"],
    )
    facts = {
        "pid": 31088, "created_at": 99.0,
        "command_line": stack.subprocess.list2cmdline(service.command),
    }
    saved = None
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "listening_pid", lambda _port: 31088)
    monkeypatch.setattr(stack, "shared_browser_process_query", lambda _pid: SimpleNamespace(error=None, facts=facts))
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    monkeypatch.setattr(stack, "read_pid_record", lambda _service: saved)
    monkeypatch.setattr(stack, "read_pid", lambda _service: 31088 if saved else None)

    def record(service, pid, **kwargs):
        nonlocal saved
        saved = {"pid": pid, "created_at": kwargs["facts"]["created_at"]}
    monkeypatch.setattr(stack, "write_pid", record)

    assert stack.verify_legacy_process(service) == 31088
    assert saved["pid"] == 31088
    saved = None
    facts["command_line"] = "different-service"
    monkeypatch.setattr(stack, "write_pid", Mock(side_effect=AssertionError("must not write identity")))
    with pytest.raises(RuntimeError, match="实时命令不匹配"):
        stack.verify_legacy_process(service)


def test_recordless_legacy_listener_cannot_silently_skip_rotation(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "langgraph_2026")
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "read_pid_record", lambda _service: None)
    monkeypatch.setattr(stack, "listening_pid", lambda _port: 27576)
    monkeypatch.setattr(stack, "shared_browser_process_query", lambda _pid: SimpleNamespace(
        error=None, facts=None,
    ))
    with pytest.raises(RuntimeError, match="不能将健康端口误报为已重启的新代码"):
        stack.verify_legacy_process(svc)


def test_stopped_chrome_does_not_block_full_restart_preflight(monkeypatch):
    """A browser with no PID record has no legacy generation to upgrade."""
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "read_pid_record", lambda _service: None)
    service = stack.Service("shared_chrome", "test Chrome", 9222, "/json/version")
    monkeypatch.setattr(stack, "shared_browser_process_query", Mock(
        side_effect=AssertionError("stopped Chrome must not be queried as a legacy service"),
    ))
    assert stack.verify_legacy_process(service) is None


def test_legacy_chrome_record_still_requires_manual_verification(monkeypatch):
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "read_pid_record", lambda _service: {
        "pid": 34136, "port": 9222, "cmd": [],
    })
    service = stack.Service("shared_chrome", "test Chrome", 9222, "/json/version")
    with pytest.raises(RuntimeError, match="不支持旧代自动接管"):
        stack.verify_legacy_process(service)


def test_listener_lookup_supports_all_local_hosts_and_rejects_ambiguous_owner(monkeypatch):
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    run = Mock()
    monkeypatch.setattr(stack.subprocess, "run", run)
    run.return_value = SimpleNamespace(returncode=0, stdout=b"9692\r\n")
    assert stack.listening_pid(8200) == 9692
    script = run.call_args.kwargs["input"].decode("utf-8")
    assert "'0.0.0.0'" in script
    for port in (8200, 3782, 2026, 2027, 2028, 9222):
        assert stack.listening_pid(port) == 9692
    run.return_value = SimpleNamespace(returncode=0, stdout=b"")
    assert stack.listening_pid(8200) is None


def test_legacy_restart_verifies_before_stop_and_never_claims_code_reload(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "langgraph_worker_1")
    calls = []
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "verify_legacy_process", lambda service: calls.append(service.key) or 777)
    monkeypatch.setattr(stack, "cmd_stop", lambda _args: calls.append("stop") or 0)
    monkeypatch.setattr(stack, "cmd_start", lambda _args: calls.append("start") or 0)
    monkeypatch.setattr(stack, "listening_pid", lambda _port: None)
    assert stack.cmd_restart(start_args(action="restart", only="2027", mcp=False)) == 0
    assert calls == [svc.key, "stop", "start"]


def test_exited_child_only_clears_its_own_foreground_generation(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    alive = iter([True, False])
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: next(alive, False))
    monkeypatch.setattr(stack, "time", SimpleNamespace(sleep=lambda _seconds: None))
    monkeypatch.setattr(stack, "clear_pid", Mock())
    with patch.object(stack, "terminate") as terminate:
        assert stack.follow([svc], [(svc, 7412)]) == 1
    terminate.assert_not_called()
    stack.clear_pid.assert_called_once_with(svc, expected_pid=7412)


def test_stop_preserves_unresolved_pid_and_starts_nothing_after_failure(monkeypatch):
    monkeypatch.setattr(stack, "read_pid", lambda _service: (_ for _ in ()).throw(RuntimeError("identity unavailable")))
    assert stack.cmd_stop(Namespace(web_mode="start", only="2027")) == 1

    monkeypatch.setattr(stack, "cmd_stop", lambda _args: 1)
    monkeypatch.setattr(stack, "cmd_start", lambda _args: pytest.fail("stop failure must not start replacements"))
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    assert stack.cmd_restart(start_args(action="restart", only="2027", mcp=False)) == 1


def test_restart_build_failure_and_mcp_failure_preserve_old_services(monkeypatch):
    monkeypatch.setattr(stack, "cmd_stop", lambda _args: pytest.fail("preflight failure must preserve old services"))
    monkeypatch.setattr(stack, "cmd_start", lambda _args: pytest.fail("preflight failure must preserve old services"))
    monkeypatch.setattr(stack, "_build_web_runtime", lambda: (_ for _ in ()).throw(SystemExit("build failed")))
    assert stack.cmd_restart(start_args(action="restart")) == 1

    monkeypatch.setattr(stack, "_build_web_runtime", lambda: pytest.fail("web selection did not match"))
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    monkeypatch.setattr(stack, "ensure_mcps", lambda: False)
    assert stack.cmd_restart(start_args(action="restart", only="2027")) == 1


def test_restart_rechecks_tools_after_backend_comes_back(monkeypatch):
    calls = []
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port == 8200)
    monkeypatch.setattr(stack, "ensure_mcps", lambda: calls.append("verify") or False)
    assert stack.cmd_restart(start_args(action="restart", only="2027")) == 1
    assert calls == ["verify"]


def test_legacy_restart_entry_delegates_to_shared_orchestrator():
    from scripts import restart_all_services as legacy

    with patch.object(legacy, "stack_main", return_value=7) as orchestrate:
        assert legacy.main([]) == 7
        assert orchestrate.call_args.args[0] == ["restart"]
        assert legacy.main(["--child", "status"]) == 7
        assert orchestrate.call_args.args[0] == ["status"]
        assert legacy.main(["destroy"]) == 2


def test_chrome_first_registration_does_not_inherit_stale_owner_timestamp(monkeypatch):
    from types import SimpleNamespace

    facts = {
        "pid": 4821, "executable_path": "C:/Program Files/Google/Chrome/chrome.exe",
        "command_line": "--remote-debugging-port=9222", "created_at": 200.0,
    }
    proc = SimpleNamespace(pid=4821, poll=lambda: None)
    monkeypatch.setattr(stack, "shared_browser_process_query", lambda pid: SimpleNamespace(error=None, facts=facts))
    calls = []
    monkeypatch.setattr(
        stack, "browser_process_matches",
        lambda _pid, **kwargs: calls.append(kwargs) or True,
    )
    import argparse
    monkeypatch.setattr(stack, "Service", argparse.Namespace)
    monkeypatch.setattr(stack, "probe_cdp", lambda: {"browser": "Chrome"})
    stack.wait_chrome_ready(SimpleNamespace(startup_timeout=1.0), proc, timeout=1.0)
    assert calls == [{"owner": facts, "facts": facts}]
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_process_matches
    import deeptutor.testlab_backend.agents.web_mcp.shared_browser as browser
    monkeypatch.setattr(browser, "managed_browser_identity", lambda: {"pid": 16820, "created_at": 100.0})
    monkeypatch.setattr(browser, "profile_dir", lambda: Path("D:/profile"))
    monkeypatch.setattr(browser, "cdp_endpoint", lambda: "http://127.0.0.1:9222")
    facts["command_line"] = "--remote-debugging-port=9222 --user-data-dir=D:/profile"
    assert browser_process_matches(4821, facts=facts) is False


def test_terminate_refuses_stale_pid(tmp_path):
    svc = service(tmp_path)
    with patch.object(stack, "pid_matches_service", return_value=None):
        assert stack.terminate(svc, 999) is False


def test_worker_start_restores_missing_api_and_checks_mcp_before_worker(monkeypatch):
    calls = []
    healthy_ports = {8200}
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in healthy_ports)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "ensure_mcps", lambda: calls.append("mcp") or True)
    monkeypatch.setattr(stack, "_prepare_web_runtime", lambda: pytest.fail("worker selection must not build web"))
    monkeypatch.setattr(stack, "spawn", lambda service: calls.append(service.key) or 2020)
    monkeypatch.setattr(stack, "wait_healthy", lambda service, *_args: healthy_ports.add(service.port) or True)
    assert stack.cmd_start(start_args(only="2027")) == 0
    assert calls == ["mcp", "langgraph_2026", "langgraph_worker_1"]


def test_api_restart_does_not_spawn_filtered_dependencies(monkeypatch):
    monkeypatch.setattr(stack, "listening_pid", lambda _port: None)
    calls = []
    monkeypatch.setattr(stack, "cmd_stop", lambda _args: 0)
    monkeypatch.setattr(stack, "cmd_start", lambda _args: 0)
    monkeypatch.setattr(stack.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "spawn", lambda service: calls.append(service.key) or 2500)
    assert stack.cmd_restart(start_args(action="restart", only="2026", mcp=False)) == 0
    assert calls == []


def test_worker_stop_scope_uses_canonical_key_not_dependency_names(monkeypatch):
    calls = {}
    def record_stop(_args):
        calls["stop"] = _args.only
        return 0

    def record_start(_args):
        calls["start"] = _args.only
        return 0

    monkeypatch.setattr(stack, "cmd_stop", record_stop)
    monkeypatch.setattr(stack.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "cmd_start", record_start)
    monkeypatch.setattr(stack, "listening_pid", lambda _port: None)
    assert stack.cmd_restart(start_args(action="restart", only="2027")) == 0
    assert calls == {"stop": ["langgraph_worker_1"], "start": "2027"}


def test_partial_start_does_not_continue_after_dependency_failure(monkeypatch):
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "wait_healthy", lambda *_args: False)
    monkeypatch.setattr(stack, "spawn", Mock(return_value=2200))
    monkeypatch.setattr(stack, "ensure_mcps", lambda: pytest.fail("failed API must block MCP"))
    assert stack.cmd_start(start_args(only="2027")) == 1


def test_start_pid_identity_failure_is_nonzero_without_spawn(monkeypatch):
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "read_pid", lambda _service: (_ for _ in ()).throw(RuntimeError("PID unavailable")))
    monkeypatch.setattr(stack, "spawn", lambda _service: pytest.fail("unknown PID owner must not spawn"))
    assert stack.cmd_start(start_args(mcp=False)) == 1


def test_child_env_and_frontend_public_settings_follow_repo_root(monkeypatch, tmp_path):
    monkeypatch.setattr(stack, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("DEEPTUTOR_HOME", "D:/unrelated-working-dir")
    env = stack.child_env()
    assert env["DEEPTUTOR_HOME"] == str(tmp_path)
    assert str(tmp_path / "data" / "tmp") == env["TEMP"]


def test_multi_target_restart_stops_only_explicit_keys_not_restored_dependencies(monkeypatch):
    calls = []
    monkeypatch.setattr(stack, "listening_pid", lambda _port: None)
    monkeypatch.setattr(stack, "cmd_stop", lambda args: calls.append(("stop", args.only)) or 0)
    monkeypatch.setattr(stack, "cmd_start", lambda args: calls.append(("start", args.only)) or 0)
    monkeypatch.setattr(stack.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    assert stack.cmd_restart(start_args(
        action="restart", only=["2026", "2027,langgraph_worker_2"], mcp=False,
    )) == 0
    assert calls == [
        ("stop", ["langgraph_2026", "langgraph_worker_1", "langgraph_worker_2"]),
        ("start", ["2026", "2027,langgraph_worker_2"]),
    ]


def test_scoped_foreground_host_never_observes_healthy_siblings(monkeypatch):
    backend = next(service for service in stack.build_services() if service.key == "backend_8200")
    worker = next(service for service in stack.build_services() if service.key == "langgraph_worker_1")
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port == 8200)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "health_ok", lambda service: service.port in {8200, 2026})
    monkeypatch.setattr(stack, "spawn", lambda _service, **_kwargs: 2200)
    monkeypatch.setattr(stack, "wait_healthy", lambda *_args: True)
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(stack, "pid_matches_service", lambda *_args: True)
    with patch.object(stack, "follow", return_value=0) as follow:
        assert stack.cmd_start(start_args(only="2027", foreground=True, mcp=False)) == 0
    followed_services, owned = follow.call_args.args
    assert [service.key for service in followed_services] == ["langgraph_worker_1"]
    assert [(service.key, pid) for service, pid in owned] == [("langgraph_worker_1", 2200)]
    assert backend.key == "backend_8200" and worker.key == "langgraph_worker_1"


def test_partial_restart_never_stops_shared_chrome(monkeypatch):
    checked = []

    def record_stop(args):
        checked.append((args.only, args.action))
        return 0

    monkeypatch.setattr(stack, "cmd_stop", record_stop)
    monkeypatch.setattr(stack, "cmd_start", lambda _args: 0)
    monkeypatch.setattr(stack.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(stack, "health_ok", lambda _service: False)
    monkeypatch.setattr(stack, "listening_pid", lambda _port: None)
    assert stack.cmd_restart(start_args(action="restart", only="2027", mcp=False)) == 0
    assert checked == [(["langgraph_worker_1"], "stop")]


def test_foreground_restart_requires_explicit_opt_in(monkeypatch):
    args = stack.build_parser().parse_args(["restart"])
    assert args.foreground is False
    args = stack.build_parser().parse_args(["restart", "--foreground"])
    assert args.foreground is True


def test_follow_owns_launched_pid_instead_of_shared_pid_record(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    iterations = iter([True, False])
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: next(iterations, False))
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    monkeypatch.setattr(stack, "read_pid", lambda _service: pytest.fail(
        "foreground ownership must not depend on a replaceable shared PID record"
    ))
    monkeypatch.setattr(stack, "terminate", lambda _service, _pid: False)
    assert stack.follow([svc], [(svc, 7412)]) == 1


def test_follow_exited_child_is_not_taskkilled_again(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: False)
    monkeypatch.setattr(stack, "terminate", lambda _service, _pid: pytest.fail(
        "an already exited child must not be sent to taskkill"
    ))
    assert stack.follow([svc], [(svc, 22936)]) == 1


def test_partial_foreground_stop_preserves_unselected_chrome(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")

    class InterruptingTime:
        @staticmethod
        def sleep(_seconds):
            raise KeyboardInterrupt()

    monkeypatch.setattr(stack, "time", InterruptingTime())
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(stack, "pid_matches_service", lambda _service, _pid: True)
    monkeypatch.setattr(stack, "terminate", lambda _service, _pid: True)
    monkeypatch.setattr(stack, "clear_pid", lambda _service, **_kwargs: None)
    with patch.object(stack, "cmd_stop") as stop:
        assert stack.follow([svc], [(svc, 1776)]) == 0
    stop.assert_not_called()


def test_follow_propagates_stop_failure(monkeypatch):
    class InterruptingTime:
        @staticmethod
        def sleep(_seconds):
            raise KeyboardInterrupt()

    monkeypatch.setattr(stack, "time", InterruptingTime())
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(stack, "pid_matches_service", lambda _service, _pid: True)
    monkeypatch.setattr(stack, "terminate", lambda _service, _pid: False)
    assert stack.follow([svc], [(svc, 4412)]) == 1


def test_follow_detects_exited_child_and_propagates_stop_failure(monkeypatch):
    svc = next(s for s in stack.build_services() if s.key == "backend_8200")
    alive = iter([False, True])
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: next(alive))
    monkeypatch.setattr(stack, "pid_matches_service", lambda _service, _pid: True)
    monkeypatch.setattr(stack, "terminate", lambda _service, _pid: False)
    assert stack.follow([svc], [(svc, 4412)]) == 1


def test_dev_cache_maintenance_explicitly_keeps_dev_mode():
    from deeptutor.testlab_backend.services import dev_cache_cleaner

    assert dev_cache_cleaner._stack_command("start")[-2:] == ["--web-mode", "dev"]


def test_terminate_allows_verified_listening_worker(monkeypatch, tmp_path):
    svc = service(tmp_path)
    monkeypatch.setattr(stack, "IS_WINDOWS", False)
    with patch.object(stack, "port_in_use", return_value=True), patch.object(
        stack, "pid_matches_service", return_value=True
    ), patch.object(stack.os, "killpg", create=True) as killpg, patch.object(
        stack.os, "getpgid", return_value=999, create=True
    ), patch.object(stack, "pid_alive", return_value=False):
        assert stack.terminate(svc, 999) is True
    killpg.assert_called_once()
