import asyncio
import json
from contextlib import asynccontextmanager
import os
import sys
import subprocess
import signal
import threading
import time
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4
from io import BytesIO
from urllib.error import HTTPError

from fastapi import HTTPException

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from scripts.verify_wsf1043_formal_suite import (
    _http_report_access,
    _independent_checks,
    _parse_junit_bytes,
    _redacted_text,
    _redact_account_arguments,
    _sanitized_http_evidence,
)

from deeptutor.testlab_backend.api.v2.web_tests import update_web_test
from deeptutor.testlab_backend.services.web_case_runner import execute_web_suite
from deeptutor.testlab_backend.services.web_test_service import WebTestService


@pytest.mark.asyncio
async def test_update_api_forwards_runner_base_url():
    service = Mock(update_web_test=AsyncMock(return_value={"id": "test"}))
    await update_web_test("PR-1", str(uuid4()), service, base_url="https://app.example")
    assert service.update_web_test.await_args.kwargs["base_url"] == "https://app.example"


@pytest.mark.asyncio
async def test_scheduled_web_execution_always_uses_headless_browser():
    from deeptutor.testlab_backend.services.task_scheduler import _exec_web

    scene_id = uuid4()
    project = SimpleNamespace(id=uuid4(), identifier="PR-test")
    session = Mock()
    session.get = AsyncMock(return_value=SimpleNamespace(
        id=scene_id, display_name="登录", project_id=project.id,
    ))
    query = Mock()
    query.scalars.return_value.all.return_value = [Mock(identifier="WT-1")]
    session.execute = AsyncMock(return_value=query)
    task = SimpleNamespace(
        target_ids=[str(scene_id)],
        target_config={"headless": False, "base_url": "https://app.example"},
    )
    run = SimpleNamespace(
        id=uuid4(), identifier="WTR-parent",
        execution_config={"scenarios": [{"scenario_id": str(scene_id), "status": "passed"}]},
        total_tests=1, passed_tests=1, failed_tests=0, skipped_tests=0, status="completed",
    )
    session.get = AsyncMock(side_effect=[
        SimpleNamespace(id=scene_id, display_name="登录", project_id=project.id), run,
    ])
    async def aggregate(*_, **__):
        return {"run_id": str(run.id)}
    with patch(
        "deeptutor.testlab_backend.services.test_execution_aggregation.execute_web_suites",
        new=AsyncMock(side_effect=aggregate),
    ) as execute, patch(
        "deeptutor.testlab_backend.services.test_execution_aggregation.wait", new=AsyncMock(),
    ):
        summary = await _exec_web(session, project, task)

    assert execute.await_args.kwargs["execution_config"] == {
        "headless": True, "base_url": "https://app.example",
    }
    assert task.target_config["headless"] is False
    assert summary[0]["status"] == "passed"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["headful", "headless"])
async def test_generate_tests_forwards_browser_mode_to_both_runtime_contracts(mode):
    from deeptutor.testlab_backend.api.v2.web_functions import (
        GenerateTestsRequest,
        generate_tests_for_sub_function,
    )

    project_id = uuid4()
    sub_function_id = uuid4()
    session = Mock()
    session.refresh = AsyncMock()
    scene_query = Mock(
        scalar_one_or_none=Mock(return_value=Mock(
            identifier="WSF-1", display_name="login", total_test_cases=3,
        ))
    )
    attachments_query = Mock()
    attachments_query.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(side_effect=[scene_query, attachments_query])
    service = Mock(
        session=session,
        project_repo=Mock(get_by_identifier=AsyncMock(return_value=Mock(id=project_id))),
    )
    http_request = Mock()
    http_request.headers = {}
    http_request.cookies = {}
    payloads = []

    class Response:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            import json
            return json.dumps(self.data).encode("utf-8")

    def invoke(request, timeout):
        import json
        payloads.append(json.loads(request.data))
        if request.full_url.endswith("/assistants/search"):
            return Response([{"graph_id": "web_agent", "assistant_id": "web-agent-1"}])
        if request.full_url.endswith("/threads"):
            return Response({"thread_id": "thread-1"})
        return Response({"messages": []})

    with patch("urllib.request.build_opener", return_value=Mock(open=invoke)):
        response = await generate_tests_for_sub_function(
            "PR-1", str(sub_function_id), GenerateTestsRequest(web_execution_mode=mode),
            http_request, service, Mock(id=uuid4()),
        )

    assert response.data["total_test_cases_added"] == 3
    run_request = next(item for item in payloads if "config" in item)
    assert run_request["config"]["configurable"]["web_execution_mode"] == mode
    assert run_request["context"]["web_execution_mode"] == mode
    assert run_request["config"]["configurable"]["sub_function_id"] == str(sub_function_id)
    assert run_request["context"]["sub_function_id"] == str(sub_function_id)
    prompt = run_request["input"]["messages"][0]["content"]
    assert "加载 orchestrator" in prompt
    assert "BrowserSkill 优先" in prompt
    assert "可见模式双探索" not in prompt
    assert "两类工具都必须" not in prompt
    assert "依赖登录成功案例不允许只写文字" in prompt


@pytest.mark.asyncio
async def test_web_test_filter_returns_scene_and_script_location():
    service = WebTestService.__new__(WebTestService)
    project_id = uuid4()
    sub_function_id = uuid4()
    web_test = Mock(
        id=uuid4(), identifier="WT-1", name="suite", base_url="https://app.example",
        description=None, script_path="tests/PR-1/WT-1/test_case.py",
        sub_function_id=sub_function_id, script_format="playwright",
        script_language="python", total_pages=1, total_flows=1,
        created_at=__import__("datetime").datetime.now(), updated_at=None,
    )
    service._get_project_by_identifier = AsyncMock(return_value=Mock(id=project_id))
    service.web_test_repo = Mock(get_by_project=AsyncMock(return_value=([web_test], 1)))
    result = await service.list_web_tests(
        "PR-1", page_size=100, sub_function_id=sub_function_id,
    )
    assert service.web_test_repo.get_by_project.await_args.kwargs["sub_function_id"] == sub_function_id
    assert result["items"][0]["sub_function_id"] == str(sub_function_id)
    assert result["items"][0]["script_path"] == "tests/PR-1/WT-1/test_case.py"


@pytest.mark.asyncio
async def test_service_persists_normalized_url_and_returns_it():
    service = WebTestService.__new__(WebTestService)
    updated = Mock(id=uuid4(), identifier="WT-1", name="suite", description=None,
                   base_url="https://app.example", test_config={}, updated_at=None)
    project_id = uuid4()
    service._get_project_by_identifier = AsyncMock(return_value=Mock(id=project_id))
    service.web_test_repo = Mock(
        get_by_id=AsyncMock(return_value=Mock(project_id=project_id)),
        update=AsyncMock(return_value=updated),
    )
    result = await service.update_web_test("PR-1", str(uuid4()), base_url="https://app.example/")
    assert service.web_test_repo.update.await_args.kwargs["base_url"] == "https://app.example"
    assert result["base_url"] == "https://app.example"
    with pytest.raises(ValueError):
        await service.update_web_test("PR-1", str(uuid4()), base_url="file:///etc/passwd")


@pytest.fixture
def python_script_service(tmp_path):
    script = tmp_path / "test_scene.py"
    script.write_text("def test_old(): pass", encoding="utf-8")
    service = WebTestService.__new__(WebTestService)
    project_id = uuid4()
    web_test = Mock(
        id=uuid4(), project_id=project_id,
        script_language="python", script_path="tests/PR-1/WT-1/test_case.py",
        sub_function_id=uuid4(),
    )
    attachment = Mock(
        object_name="test.py", content_type="text/x-python", file_size=10,
    )
    service._get_project_by_identifier = AsyncMock(
        return_value=Mock(id=project_id)
    )
    service.web_test_repo = Mock(get_by_id=AsyncMock(return_value=web_test))
    service._scene_script_attachment = AsyncMock(return_value=attachment)
    service.session = Mock(add=Mock(), rollback=AsyncMock())
    service.web_test_id = str(web_test.id)
    return service, script, attachment


@pytest.mark.asyncio
async def test_python_script_save_updates_attachment_then_formal_file(python_script_service):
    service, script, attachment = python_script_service
    with patch(
        "deeptutor.testlab_backend.services.webtest_workspace.resolve_script",
        return_value=script,
    ), patch("deeptutor.testlab_backend.services.web_test_service.MinIOClient.download_file", return_value=b"old"), patch(
        "deeptutor.testlab_backend.services.web_test_service.MinIOClient.upload_bytes"
    ) as upload:
        await service.update_test_script("PR-1", service.web_test_id, "def test_new(): pass")

    assert script.read_text(encoding="utf-8") == "def test_new(): pass"
    assert upload.call_count == 1
    assert upload.call_args.kwargs["data"] == b"def test_new(): pass"
    assert attachment.file_size == len(b"def test_new(): pass")
    assert service.session.add.call_args.args[0] is attachment


@pytest.mark.asyncio
async def test_python_script_upload_failure_does_not_edit_formal_file(python_script_service):
    service, script, attachment = python_script_service
    original = script.read_text(encoding="utf-8")
    with patch(
        "deeptutor.testlab_backend.services.webtest_workspace.resolve_script",
        return_value=script,
    ), patch("deeptutor.testlab_backend.services.web_test_service.MinIOClient.download_file", return_value=b"old"), patch(
        "deeptutor.testlab_backend.services.web_test_service.MinIOClient.upload_bytes", side_effect=OSError("storage unavailable")
    ):
        from deeptutor.testlab_backend.utils.exceptions import ConflictException
        with pytest.raises(ConflictException, match="旧脚本保持不变"):
            await service.update_test_script("PR-1", service.web_test_id, "def test_new(): pass")

    assert script.read_text(encoding="utf-8") == original
    assert attachment.file_size == 10
    service.session.add.assert_not_called()


@pytest.mark.asyncio
async def test_python_script_disk_failure_restores_attachment_and_metadata(python_script_service):
    service, script, attachment = python_script_service
    original = script.read_text(encoding="utf-8")
    old_size = attachment.file_size

    def fail_write(*_args, **_kwargs):
        raise OSError("disk readonly")

    with patch(
        "deeptutor.testlab_backend.services.webtest_workspace.resolve_script",
        return_value=script,
    ), patch("deeptutor.testlab_backend.services.web_test_service.MinIOClient.download_file", return_value=b"old"), patch(
        "deeptutor.testlab_backend.services.web_test_service.MinIOClient.upload_bytes"
    ) as upload, patch("pathlib.Path.write_text", side_effect=fail_write):
        with pytest.raises(OSError, match="disk readonly"):
            await service.update_test_script("PR-1", service.web_test_id, "def test_new(): pass")

    assert script.read_text(encoding="utf-8") == original
    assert [call.kwargs["data"] for call in upload.call_args_list] == [
        b"def test_new(): pass", b"old",
    ]
    service.session.rollback.assert_awaited_once()
    assert attachment.file_size == old_size


@pytest.mark.asyncio
async def test_python_script_rollback_failure_is_explicit(python_script_service):
    service, script, attachment = python_script_service
    previous_size = attachment.file_size
    with patch(
        "deeptutor.testlab_backend.services.webtest_workspace.resolve_script",
        return_value=script,
    ), patch("deeptutor.testlab_backend.services.web_test_service.MinIOClient.download_file", return_value=b"old"), patch(
        "deeptutor.testlab_backend.services.web_test_service.MinIOClient.upload_bytes", side_effect=[None, OSError("restore unavailable")]
    ), patch("pathlib.Path.write_text", side_effect=OSError("disk readonly")):
        from deeptutor.testlab_backend.utils.exceptions import ConflictException
        with pytest.raises(ConflictException, match="旧版本未能完整恢复"):
            await service.update_test_script("PR-1", service.web_test_id, "def test_new(): pass")

    service.session.rollback.assert_awaited_once()
    assert attachment.file_size == previous_size


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 2])
async def test_python_script_requires_unique_scene_attachment(python_script_service, count):
    service, script, _ = python_script_service
    rows = [Mock() for _ in range(count)]
    result = Mock()
    result.scalars.return_value.all.return_value = rows
    service.session.execute = AsyncMock(return_value=result)
    web_test = service._scene_script_attachment
    service._scene_script_attachment = WebTestService._scene_script_attachment.__get__(service)
    try:
        from deeptutor.testlab_backend.utils.exceptions import ConflictException
        with pytest.raises(ConflictException, match=f"当前找到 {count} 个"):
            await service.update_test_script("PR-1", service.web_test_id, "changed")
    finally:
        service._scene_script_attachment = web_test
    assert script.read_text(encoding="utf-8") == "def test_old(): pass"


@pytest.mark.asyncio
async def test_run_history_records_effective_url():
    web_test = Mock(script_path="suite.py", base_url="https://saved.example", id=uuid4())
    result = {
        "identifier": "WTR-test", "duration_ms": 1, "case_details": [],
        "failure_category": None, "stats": {"total": 0, "skipped": 0},
        "passed": 0, "failed": 0, "status": "completed", "report_path": "report.html",
        "error_message": None, "output_text": "", "memory_hint": None,
        "midscene_hint": None, "timed_out": False,
    }
    db = Mock(add=Mock(), commit=AsyncMock(), refresh=AsyncMock(side_effect=lambda run: setattr(run, "id", uuid4())))
    with patch("deeptutor.testlab_backend.services.web_case_runner.resolve_script", return_value=Mock()), patch(
        "deeptutor.testlab_backend.services.web_case_runner._execute_pytest", new=AsyncMock(return_value=result)
    ) as execute:
        await execute_web_suite(db, Mock(id=uuid4()), web_test)
    execute.assert_awaited_once()
    assert execute.await_args.kwargs["base_url"] == "https://saved.example"
    assert db.add.call_args.args[0].execution_config["base_url"] == "https://saved.example"
    assert db.commit.await_count == 3, "登记 running、持久化启动标记、保存结果应分别提交"


@pytest.mark.asyncio
async def test_run_records_config_before_and_after_execution():
    web_test = Mock(script_path="suite.py", base_url="http://old.example", id=uuid4())
    db = Mock(add=Mock(), commit=AsyncMock(), refresh=AsyncMock(side_effect=lambda run: setattr(run, "id", uuid4())))
    executing = asyncio.Event()
    release = asyncio.Event()
    observed = []

    async def fake_pytest(*args, **kwargs):
        observed.append((web_test.base_url, db.add.call_args.args[0].status,
                         db.add.call_args.args[0].execution_config["base_url"]))
        executing.set()
        await release.wait()
        return {
            "identifier": kwargs["run_identifier"], "duration_ms": 1,
            "case_details": [], "failure_category": None,
            "stats": {"total": 0, "skipped": 0}, "passed": 0, "failed": 0,
            "status": "completed", "report_path": "report.html",
            "error_message": None, "output_text": "", "memory_hint": None,
            "midscene_hint": None, "timed_out": False,
        }

    task = asyncio.create_task(execute_web_suite(
        db, Mock(id=uuid4()), web_test,
        execution_config={"base_url": "https://new.example", "persist_base_url": True, "timeout": 60},
    ))
    with patch("deeptutor.testlab_backend.services.web_case_runner.resolve_script", return_value=Mock()), patch(
        "deeptutor.testlab_backend.services.web_case_runner._execute_pytest", new=fake_pytest,
    ):
        await asyncio.wait_for(executing.wait(), 1)
        assert observed == [("https://new.example", "running", "https://new.example")]
        run = db.add.call_args.args[0]
        release.set()
        result = await asyncio.wait_for(task, 1)
        assert run.status == "completed"
        assert result["base_url"] == result["persisted_base_url"] == "https://new.example"


@pytest.mark.asyncio
async def test_agent_suite_run_persists_explicit_url():
    from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import run_webtest_suite

    session = AsyncMock()
    web_test = Mock(
        id=uuid4(), project_id=uuid4(), script_language="python", base_url="http://old.example"
    )
    session.get = AsyncMock(side_effect=[web_test, Mock(id=web_test.project_id), None])
    factory = Mock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=None)
    runner = Mock(normalize_base_url=Mock(return_value="https://app.example"))
    aggregate = AsyncMock(return_value={
        "run_id": str(uuid4()), "identifier": "WTR-background", "status": "running",
    })
    with patch("deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools.async_session_factory", factory), patch(
        "deeptutor.testlab_backend.services.web_case_runner", runner
    ), patch(
        "deeptutor.testlab_backend.services.test_execution_aggregation.execute_web_suites", aggregate,
    ):
        result = await run_webtest_suite.coroutine(str(web_test.id), base_url="https://app.example/")
    assert result["success"] is None and result["status"] == "running"
    assert aggregate.await_args.kwargs["execution_config"]["persist_base_url"] is True
    assert aggregate.await_args.kwargs["execution_config"]["base_url"] == "https://app.example"
    session.get = AsyncMock(side_effect=[web_test, Mock(id=web_test.project_id)])
    with patch("deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools.async_session_factory", factory), patch(
        "deeptutor.testlab_backend.services.web_case_runner.normalize_base_url", side_effect=ValueError("invalid")
    ):
        result = await run_webtest_suite.coroutine(str(web_test.id), base_url="file:///etc/passwd")
    assert result == {"success": False, "error": "invalid"}


@pytest.mark.asyncio
async def test_execution_status_reads_real_terminal_result_and_does_not_resubmit():
    from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import get_test_execution_status
    from deeptutor.testlab_backend.models.web_test import WebTestRun

    run_id = uuid4()
    run = WebTestRun(
        id=run_id, project_id=uuid4(), web_test_id=uuid4(),
        identifier="WTR-status-query", status="running",
        execution_config={
            "execution_started": True, "batch_name": "订单管理",
            "progress": {"phase": "executing", "completed_steps": ["已登记"],
                         "current_step": "正在执行订单用例"},
        },
    )
    session = AsyncMock()
    session.get = AsyncMock(return_value=run)
    session.refresh = AsyncMock()
    factory = Mock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=None)
    recovery = AsyncMock(return_value={"scanned": 1, "recovered": 0})
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools.async_session_factory", factory,
    ), patch(
        "deeptutor.testlab_backend.services.web_case_runner.recover_web_runs", recovery,
    ):
        in_progress = await get_test_execution_status.coroutine(str(run_id))
        run.status = "failed"
        run.error_message = "实际订单 Toast 断言失败"
        run.failed_tests = 1
        run.total_tests = 2
        terminal = await get_test_execution_status.coroutine(str(run_id))
    assert in_progress["success"] is None and in_progress["status"] == "running"
    assert in_progress["current_step"] == "正在执行订单用例"
    assert terminal["success"] is False and terminal["status"] == "failed"
    assert terminal["error_message"] == "实际订单 Toast 断言失败"
    assert recovery.await_count == 2
    assert session.get.await_count == 2


@pytest.mark.asyncio
async def test_script_resave_preserves_calibrated_suite_url():
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import _register_web_suite

    session = AsyncMock()
    existing = Mock(identifier="WT-1", id=uuid4(), base_url="https://app.example")
    session.get = AsyncMock(return_value=Mock(identifier="PR-1"))
    result = Mock()
    result.scalars.return_value.first.return_value = existing
    session.execute = AsyncMock(return_value=result)
    session.refresh = AsyncMock()
    with patch(
        "deeptutor.testlab_backend.services.webtest_workspace.save_suite_script",
        return_value=(Mock(), "tests/PR-1/WT-1/test_case.py"),
    ):
        result = await _register_web_suite(
            session,
            Mock(project_id=uuid4(), id=uuid4(), folder_id=None,
                 function_id=None, display_name="name"),
            "def test_example(): pass",
        )
    assert existing.base_url == "https://app.example"
    assert result["web_test_id"] == str(existing.id)


def test_registry_rebind_preserves_all_other_servers(tmp_path):
    from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig
    from deeptutor.testlab_backend.services.mcp_registry_sync import BUILTIN_RAG, sync_agent_binding

    config = MCPConfig(servers={
        "rag": MCPServerConfig(type="streamableHttp", url="http://127.0.0.1:8008/mcp", enabled=False),
        "playwright": MCPServerConfig(type="streamableHttp", url="http://127.0.0.1:8931/mcp"),
    })
    path = tmp_path / "mcp.json"
    with patch("deeptutor.services.mcp.config.mcp_config_path", return_value=path), patch(
        "deeptutor.services.mcp.config.save_mcp_config", side_effect=lambda cfg: path.write_text(cfg.model_dump_json())
    ), patch("deeptutor.testlab_backend.services.mcp_registry_sync.load_mcp_config", return_value=config), patch(
        "deeptutor.testlab_backend.services.mcp_registry_sync.save_mcp_config",
        side_effect=lambda cfg: path.write_text(cfg.model_dump_json()),
    ) as save:
        sync_agent_binding("rag", enabled=True, agents=["web_agent"])
    import json
    saved = json.loads(path.read_text())
    assert saved["servers"]["rag"]["enabled"] is True
    assert saved["servers"]["rag"]["agents"] == ["web_agent"]
    assert saved["servers"]["rag"]["catalog_entry"] == BUILTIN_RAG
    assert saved["servers"]["playwright"]["args"] == config.servers["playwright"].args
    assert save.call_args.args[0].servers["playwright"] is config.servers["playwright"]


def test_connection_patch_updates_actual_dsh_registry_without_secrets(tmp_path):
    from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig
    from deeptutor.testlab_backend.services.mcp_registry_sync import sync_server_definition

    config = MCPConfig(servers={
        "playwright": MCPServerConfig(command="npx", args=["-y", "@playwright/mcp@latest"], agents=["web_agent"]),
        "bsk": MCPServerConfig(type="stdio", command="bsk", agents=["web_agent", "chat_agent"]),
    })
    path = tmp_path / "mcp.json"
    saved = []
    with patch("deeptutor.testlab_backend.services.mcp_registry_sync.load_mcp_config", return_value=config), patch(
        "deeptutor.testlab_backend.services.mcp_registry_sync.save_mcp_config", side_effect=saved.append,
    ):
        sync_server_definition(SimpleNamespace(
            slug="playwright", transport="streamable_http", command="D:/Node.js/node.exe",
            args=["D:/repo/data/mcp-bin/playwright/node_modules/@playwright/mcp/cli.js"], url="http://127.0.0.1:8931/mcp", enabled=True,
        ))
        sync_server_definition(SimpleNamespace(
            slug="browserskill", transport="stdio", command="C:/Users/huawei/.local/bin/bsk.exe",
            args=["mcp"], url=None, enabled=True,
        ))
    assert saved[0].servers["playwright"].command == "D:/Node.js/node.exe"
    assert saved[0].servers["playwright"].agents == ["web_agent"]
    assert saved[1].servers["browserskill"].command.endswith("bsk.exe")
    assert saved[1].servers["browserskill"].agents == ["web_agent", "chat_agent"]
    assert "bsk" not in saved[1].servers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("xml", "expected_total", "expected_failed"),
    [
        (b'<testsuite tests="2" failures="1" errors="0" skipped="0" time="0.4"><testcase classname="suite" name="passes" time="0.1"/><testcase classname="suite" name="fails" time="0.3"><failure message="expected dialog to close">trace</failure></testcase></testsuite>', 2, 1),
        (b"", 0, 0),
    ],
)
async def test_pytest_preserves_complete_junit_but_not_interrupted_output(
    tmp_path, monkeypatch, xml, expected_total, expected_failed
):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    root = tmp_path / "webtest"
    root.mkdir()
    monkeypatch.setattr(runner, "webtest_root", lambda: root)

    def fake_process(cmd, **kwargs):
        target = Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("--junitxml=")))
        target.write_bytes(xml)
        (kwargs["temp_dir"] / "pytest-output.log").write_bytes(
            b"test complete" if xml else b"test interrupted"
        )
        return (int(expected_failed > 0), False) if xml else (None, True)

    monkeypatch.setattr(runner, "generate_single_file_report", lambda *args: None)
    # pytest 被中断时，空 XML 不登记为可下载产物；完整 XML 必须留在正式目录。
    with patch.object(runner, "_run_pytest_process", side_effect=fake_process) as process:
        result = await runner._execute_pytest(
            Mock(identifier="PR-1"), script_abs=root / "test.py", base_url=None,
            headless=True, timeout=1, run_identifier="WTR-test",
        )
    junit = root / "allure-reports" / "PR-1" / "WTR-test" / "junit.xml"
    if xml:
        assert result["passed"] == 1 and result["failed"] == 1
        assert result["junit_path"] == "allure-reports/PR-1/WTR-test/junit.xml"
        assert junit.exists(), "真实 pytest 报告目录中的 XML 必须保留"
    else:
        assert result["timed_out"] is True
        assert result["junit_path"] is None
    assert (root / "allure-reports" / "PR-1" / "WTR-test").is_dir()
    assert result["stats"]["total"] == expected_total
    assert result["failed"] == expected_failed
    child_env = process.call_args.kwargs["env"]
    assert child_env["TEMP"] == child_env["TMP"] == child_env["TMPDIR"]
    assert "WTR-test" in child_env["TEMP"]
    assert child_env["TEMP"].replace("\\", "/").startswith(str(tmp_path / "webtest").replace("\\", "/"))
    assert child_env["PYTHONUNBUFFERED"] == "1"
    assert child_env["WEBTEST_PLATFORM_URL"] == runner.settings.platform_rest_url


@pytest_asyncio.fixture
async def recovery_db(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    # 装载与本测试关联的完整 ORM 模型，避免 SQLite create_all 跳过未知外键目标。
    from deeptutor.testlab_backend.models.project import Project  # noqa: F401
    from deeptutor.testlab_backend.models.web_test import WebTestRun  # noqa: F401
    from deeptutor.testlab_backend.models.base import Base

    assert "projects" in Base.metadata.tables, "必须建测试用的 projects 表"
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'recovery-test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _aware_utc(value):
    return value.replace(tzinfo=__import__("datetime").timezone.utc)


@pytest.mark.asyncio
async def test_web_recovery_owner_identity_and_time_boundaries(monkeypatch):
    from deeptutor.testlab_backend.models.web_test import WebTestRun
    from deeptutor.testlab_backend.services import web_case_runner as runner

    alive = SimpleNamespace(
        is_running=lambda: True, status=lambda: "running", create_time=lambda: 1000.0,
        cmdline=lambda: ["python", "scripts/start_langgraph_worker.py", "2027"],
    )
    process = Mock(return_value=alive)
    monkeypatch.setattr("psutil.Process", process)
    created = _aware_utc(__import__("datetime").datetime(2026, 11, 16, 10, 0))
    run = Mock(spec=WebTestRun, created_at=created,
               execution_config={"owner": "langgraph_worker_1:4321",
                                 "owner_started_at": 1000.0, "timeout": 300,
                                 "execution_started": True})
    # 运行时长不是回收依据；脚本、端口和进程启动时间都一致才保留。
    assert runner.recovery_reason(run) is None
    process.assert_called_with(4321)
    alive.cmdline = lambda: ["python", "other-script.py", "2027"]
    assert "worker 已退出" in runner.recovery_reason(run)
    alive.cmdline = lambda: ["python", "scripts/start_langgraph_worker.py", "2028"]
    assert "worker 已退出" in runner.recovery_reason(run)
    alive.cmdline = lambda: ["python", "scripts/start_langgraph_worker.py", "2027"]
    alive.create_time = lambda: 2000.0
    assert "worker 已退出" in runner.recovery_reason(run), "PID 复用不是原 owner 存活"
    # 本实现之前的持久化字段是 epoch 秒；字符串、NaN 等不能冒充新进程身份。
    for legacy_or_invalid in (None, "1000.0", float("nan"), True):
        run.execution_config["owner_started_at"] = legacy_or_invalid
        alive.create_time = lambda: 2000.0
        assert runner.recovery_reason(run) is None, "旧记录不因无法比较时间而被误杀"
    run.execution_config["execution_started"] = False
    run.execution_config["owner"] = None
    assert runner.recovery_reason(run) is None


def test_web_recovery_process_and_permission_boundaries(monkeypatch):
    import psutil
    from deeptutor.testlab_backend.services import web_case_runner as runner

    monkeypatch.setattr(
        "psutil.Process", Mock(side_effect=psutil.NoSuchProcess(pid=4321)),
    )
    assert runner._owner_is_alive("langgraph_worker_1:4321", started_at=1000.0) is False
    monkeypatch.setattr(
        "psutil.Process", Mock(side_effect=psutil.AccessDenied(pid=4321)),
    )
    assert runner._owner_is_alive("langgraph_worker_1:4321", started_at=1000.0) is None
    alive = SimpleNamespace(
        is_running=lambda: True, status=lambda: "running", create_time=lambda: 1000.0,
        cmdline=lambda: ["python", "anything.py"],
    )
    monkeypatch.setattr("psutil.Process", Mock(return_value=alive))
    # 未登记身份的进程和未知 worker 标签均没有失效证据。
    assert runner._owner_is_alive("external_worker:4321", started_at=1000.0) is None
    assert runner._owner_is_alive("local:4321", started_at=1000.0) is True
    assert runner._owner_is_alive("local:4321", started_at=2000.0) is False
    alive.create_time = lambda: (_ for _ in ()).throw(psutil.AccessDenied(pid=4321))
    assert runner._owner_is_alive("langgraph_worker_1:4321", started_at=1000.0) is None
    assert runner.recovery_reason(Mock(execution_config={
        "owner": "external_worker:4321", "owner_started_at": 1000.0,
    })) is None


@pytest.mark.asyncio
async def test_web_recovery_preserves_evidence_and_does_not_edit_live_runs(recovery_db, tmp_path, monkeypatch):
    from deeptutor.testlab_backend.models.base import Base
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.web_test import WebTestRun
    from deeptutor.testlab_backend.services import web_case_runner as runner

    root = tmp_path / "webtest"
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    owner_checks = []

    def owner_is_alive(owner, *, started_at=None):
        owner_checks.append((owner, started_at))
        return False if owner == "langgraph_worker_1:77" else True

    monkeypatch.setattr(runner, "_owner_is_alive", owner_is_alive)
    factory = recovery_db
    async with factory() as session:
        async with session.bind.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        project = Project(identifier="PR-test", name="恢复测试", created_by=uuid4())
        session.add(project)
        await session.flush()
        orphan = WebTestRun(project_id=project.id, identifier="WTR-orphan", status="running",
                            created_at=_aware_utc(__import__("datetime").datetime(2026, 11, 16, 10, 0)),
                            execution_config={"owner": "langgraph_worker_1:77",
                                              "owner_started_at": 1000.0, "timeout": 300,
                                              "progress": {"phase": "executing",
                                                           "completed_steps": ["已提交后台执行"],
                                                           "current_step": "公告发布"}})
        live = WebTestRun(project_id=project.id, identifier="WTR-live", status="running",
                           created_at=orphan.created_at,
                           execution_config={"owner": "langgraph_worker_1:88", "timeout": 300})
        pending = WebTestRun(project_id=project.id, identifier="WTR-pending", status="running",
                             created_at=orphan.created_at,
                             execution_config={"owner": "langgraph_worker_1:88", "execution_started": False})
        session.add_all([orphan, live, pending])
        await session.commit()
        output = root / "allure-reports" / project.identifier / orphan.identifier / "junit.xml"
        output.parent.mkdir(parents=True)
        output.write_text('<testsuite tests="4" failures="3" errors="0" skipped="0" time="12.5"/>', encoding="utf-8")
        result = await runner.recover_web_runs(session)
        assert result == {"scanned": 3, "recovered": 1}
        assert orphan.status == "failed" and orphan.total_tests == 0
        assert orphan.error_message.startswith("执行链恢复：") and orphan.report_path is None
        assert orphan.execution_config["junit_path"].endswith("WTR-orphan/junit.xml")
        assert orphan.execution_config["recovery_evidence"]["complete_junit"] is True
        assert owner_checks[0] == ("langgraph_worker_1:77", 1000.0)
        progress = orphan.execution_config["progress"]
        assert progress["phase"] == "failed"
        assert progress["completed_steps"] == ["已提交后台执行", "执行链恢复已登记，未生成用例统计"]
        assert progress["current_step"] is None
        assert progress["blocking_issue"] == orphan.error_message
        assert progress["next_step"] == "保留现有产物，核对日志后重新提交一次运行"
        assert isinstance(orphan.execution_config["recovered_at"], str)
        assert orphan.execution_config["recovered_at"].endswith("+00:00")
        from deeptutor.testlab_backend.services.test_execution_aggregation import web_run_status

        status = web_run_status(orphan)
        assert status["success"] is False and status["current_step"] is None
        assert status["progress"]["phase"] == "failed"
        assert status["total"] == status["passed"] == status["failed"] == 0
        assert status["blocking_issue"] == orphan.error_message
        assert live.status == "running" and pending.status == "running"
        assert pending.execution_config["execution_started"] is False
        await session.commit()


@pytest.mark.asyncio
async def test_web_recovery_without_junit_or_unknown_identity_fails_closed(recovery_db, monkeypatch):
    from deeptutor.testlab_backend.models.base import Base
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.web_test import WebTestRun
    from deeptutor.testlab_backend.services import web_case_runner as runner

    factory = recovery_db
    async with factory() as session:
        async with session.bind.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        project = Project(identifier="PR-test", name="恢复测试", created_by=uuid4())
        session.add(project)
        await session.flush()
        old_orphan = WebTestRun(project_id=project.id, identifier="WTR-lost", status="running",
                                execution_config={"owner": "old:1", "timeout": 300})
        unknown = WebTestRun(project_id=project.id, identifier="WTR-unknown", status="running",
                             execution_config={"owner": None, "timeout": 300})
        session.add_all([old_orphan, unknown])
        await session.commit()
        monkeypatch.setattr(runner, "_owner_is_alive", lambda owner, *, started_at=None: False if owner is not None else None)
        result = await runner.recover_web_runs(session)
        assert result["recovered"] == 1
        assert old_orphan.status == "failed" and old_orphan.duration_ms is None
        assert old_orphan.report_path is None and old_orphan.execution_config.get("junit_path") is None
        assert unknown.status == "running"


@pytest.mark.asyncio
async def test_lifecycle_startup_calls_web_recovery(monkeypatch):
    from deeptutor.testlab_backend import integration, main
    from deeptutor.testlab_backend.config import database
    from deeptutor.testlab_backend.services import mcp_launcher, task_scheduler, testcase_pipeline

    monkeypatch.setattr(main.settings, "debug", False)
    monkeypatch.setattr(main, "ensure_default_user", AsyncMock())
    monkeypatch.setattr(main, "ensure_default_project_folder", AsyncMock())
    monkeypatch.setattr(testcase_pipeline, "recover_running_tasks", AsyncMock())
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.case_gen_state.heal_stale_task_states", AsyncMock(),
    )
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.case_gen_state.stop_task_owner", AsyncMock(),
    )
    monkeypatch.setattr(mcp_launcher, "ensure_builtin_launch_specs", AsyncMock())
    monkeypatch.setattr(task_scheduler, "start", Mock())
    monkeypatch.setattr(task_scheduler, "load_all", AsyncMock())
    monkeypatch.setattr(task_scheduler, "shutdown", Mock())
    recovery = AsyncMock(return_value={"scanned": 0, "recovered": 0})
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.web_case_runner.recover_web_runs", recovery,
    )

    class _Connection:
        async def run_sync(self, *_args):
            raise AssertionError("生命周期单元测试不得创建或修改数据库表")

    class _Begin:
        async def __aenter__(self):
            return _Connection()

        async def __aexit__(self, *_args):
            return None

    fake_engine = SimpleNamespace(begin=lambda: _Begin(), dispose=AsyncMock())
    monkeypatch.setattr(database, "engine", fake_engine)
    monkeypatch.setattr(main, "engine", fake_engine)
    app = SimpleNamespace(state=SimpleNamespace())
    # 通过真正的注册路由 lifespan 进入启动段，不用源码字符串冒充行为验收。
    from deeptutor.testlab_backend.main import lifespan

    async with lifespan(app):
        recovery.assert_awaited_once_with()
    recovery.assert_awaited_once_with()

    integration_recovery = AsyncMock(return_value={"scanned": 0, "recovered": 0})
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.web_case_runner.recover_web_runs",
        integration_recovery,
    )
    await integration.startup_testlab_backend(app)
    integration_recovery.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_agent_script_interleaved_saves_reject_stale_version(monkeypatch, tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as artifacts

    attachment = SimpleNamespace(
        id=uuid4(), file_size=3, project_id=uuid4(),
        object_name="web-tests/PR-test/script.py", entity_type=SimpleNamespace(value="web_test_script"),
        file_name="test-script.py", content_type="text/plain", created_at=None,
    )
    sub_function = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), display_name="登录",
        folder_id=None, function_id=None,
    )
    sub_function_query = Mock(scalar_one_or_none=Mock(return_value=sub_function))
    attachment_query = Mock(scalar_one_or_none=Mock(return_value=attachment))
    sessions = []

    @asynccontextmanager
    async def _session():
        # 每个 agent 有独立会话，不共享另一个请求的查询进度。
        session = Mock(
            execute=AsyncMock(side_effect=[sub_function_query, attachment_query]),
            rollback=AsyncMock(), refresh=AsyncMock(),
        )
        sessions.append(session)
        yield session

    monkeypatch.setattr(artifacts, "async_session_factory", _session)
    monkeypatch.setattr(artifacts.tempfile, "gettempdir", lambda: str(tmp_path))
    store = {"value": b"old"}
    writes = []
    reads = []
    attempt_lock = asyncio.Event()
    release_lock = asyncio.Event()
    real_lock = artifacts._script_save_lock

    @asynccontextmanager
    async def pause_first_lock(object_name, timeout=30.0):
        async with real_lock(object_name, timeout=timeout):
            if not attempt_lock.is_set():
                attempt_lock.set()
                await asyncio.wait_for(release_lock.wait(), timeout=5)
            yield

    monkeypatch.setattr(artifacts, "_script_save_lock", pause_first_lock)

    def download(_name):
        current = store["value"]
        reads.append(current)
        return current

    def upload(*, object_name, data, content_type):
        assert content_type == "text/plain"
        writes.append(data)
        store["value"] = data

    async def register(*_args):
        return {"web_test_id": str(uuid4())}

    monkeypatch.setattr(artifacts.MinIOClient, "download_file", download)
    monkeypatch.setattr(artifacts.MinIOClient, "upload_bytes", upload)
    monkeypatch.setattr(artifacts, "_register_web_suite", AsyncMock(side_effect=register))
    monkeypatch.setattr(artifacts, "select", lambda *_args: Mock(where=Mock(return_value=Mock())))
    common = dict(sub_function_id=str(sub_function.id), project_identifier="PR-test")
    # 两个写入方必须在任何新保存前取得同一个基线。
    stale_version = artifacts._content_version(store["value"])
    first = asyncio.create_task(artifacts.save_web_test_script.coroutine(
        **common, script_content="first agent", expected_version=stale_version,
    ))
    await asyncio.wait_for(attempt_lock.wait(), timeout=5)
    second = asyncio.create_task(artifacts.save_web_test_script.coroutine(
        **common, script_content="second stale agent", expected_version=stale_version,
    ))
    release_lock.set()
    first_result, second_result = await asyncio.gather(
        asyncio.wait_for(first, timeout=5), asyncio.wait_for(second, timeout=5),
    )

    assert first_result.get("success") is True, first_result
    assert first_result["content_version"] == artifacts._content_version(b"first agent")
    assert second_result["success"] is False
    assert second_result["code"] == "script_version_conflict"
    assert second_result["current_version"] == first_result["content_version"]
    assert reads == [b"old", b"first agent"]
    assert writes == [b"first agent"]
    assert store["value"] == b"first agent"
    assert artifacts._register_web_suite.await_count == 1


@pytest.mark.asyncio
async def test_agent_script_read_version_required_unavailable_and_new_save(monkeypatch, tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as artifacts

    attachment = SimpleNamespace(
        id=uuid4(), file_size=3, object_name="test.py",
        entity_type=SimpleNamespace(value="web_test_script"), file_name="test.py",
        content_type="text/plain", created_at=None,
    )
    query = Mock(scalar_one_or_none=Mock(return_value=attachment))
    session = Mock(
        execute=AsyncMock(return_value=query), refresh=AsyncMock(), rollback=AsyncMock(),
        commit=AsyncMock(), add=Mock(),
    )

    @asynccontextmanager
    async def _session():
        yield session

    monkeypatch.setattr(artifacts, "async_session_factory", _session)
    monkeypatch.setattr(artifacts.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(artifacts, "select", lambda *_args: Mock(where=Mock(return_value=Mock())))
    monkeypatch.setattr(artifacts.MinIOClient, "download_file", lambda _name: b"read-old")
    read = await artifacts.get_artifact_content.coroutine(str(attachment.id))
    assert read["success"] is True
    assert read["content"] == "read-old"
    assert read["version_algorithm"] == "sha256"
    assert read["content_version"] == artifacts._content_version(b"read-old")

    monkeypatch.setattr(artifacts.MinIOClient, "download_file", lambda _name: b"old")
    missing = await artifacts.save_web_test_script.coroutine(
        sub_function_id=str(uuid4()), project_identifier="PR-test", script_content="changed",
    )
    assert missing["code"] == "script_version_required"
    assert missing["success"] is False
    session.rollback.assert_awaited_once()

    def unavailable(_name):
        raise OSError("isolated storage failure")

    monkeypatch.setattr(artifacts.MinIOClient, "download_file", unavailable)
    unavailable_result = await artifacts.save_web_test_script.coroutine(
        sub_function_id=str(uuid4()), project_identifier="PR-test", script_content="changed",
        expected_version=artifacts._content_version(b"old"),
    )
    assert unavailable_result["code"] == "script_version_unavailable"

    sub_function = SimpleNamespace(id=uuid4(), project_id=uuid4(), display_name="新场景")
    query.scalar_one_or_none.side_effect = [sub_function, None, sub_function, None]
    upload = Mock()
    monkeypatch.setattr(artifacts.MinIOClient, "upload_bytes", upload)
    register = AsyncMock(return_value={"web_test_id": str(uuid4())})
    monkeypatch.setattr(artifacts, "_register_web_suite", register)
    created = await artifacts.save_web_test_script.coroutine(
        sub_function_id=str(uuid4()), project_identifier="PR-test", script_content="new script",
    )
    assert created.get("success") is True, created
    assert created["content_version"] == artifacts._content_version(b"new script")
    assert upload.call_count == 1
    assert register.await_count == 1
    refreshed = await artifacts.save_web_test_script.coroutine(
        sub_function_id=str(uuid4()), project_identifier="PR-test", script_content="new script",
        expected_version=artifacts._content_version(b""),
    )
    assert refreshed.get("success") is True, refreshed
    assert refreshed["content_version"] == artifacts._content_version(b"new script")


@pytest.mark.asyncio
async def test_script_lock_failure_timeout_and_close_paths(monkeypatch, tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as artifacts

    monkeypatch.setattr(artifacts.tempfile, "gettempdir", lambda: str(tmp_path))
    opened = []
    def track_open(_self, *args, **kwargs):
        handle = Mock(close=Mock(), seek=Mock(), fileno=Mock(return_value=0))
        opened.append(handle)
        return handle

    monkeypatch.setattr(Path, "open", track_open)
    for error in [OSError("held"), TimeoutError("expired"), OSError("denied")]:
        acquire = Mock(side_effect=error)
        monkeypatch.setattr(artifacts, "_acquire_script_lock", acquire)
        with pytest.raises(type(error)):
            async with artifacts._script_save_lock("object", timeout=0.001):
                pytest.fail("锁未获取成功，不应进入保存段")
        assert len(opened) == 1 and opened.pop().close.call_count == 1

    monkeypatch.setattr(artifacts, "_acquire_script_lock", Mock())
    if os.name == "nt":
        import msvcrt
        monkeypatch.setattr(msvcrt, "locking", Mock(side_effect=OSError("unlock failed")))
    else:
        import fcntl
        monkeypatch.setattr(fcntl, "flock", Mock(side_effect=OSError("unlock failed")))
    with pytest.raises(OSError, match="unlock failed"):
        async with artifacts._script_save_lock("object"):
            pass
    assert opened.pop().close.call_count == 1

    cancelling = Mock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(artifacts, "_acquire_script_lock", cancelling)
    with pytest.raises(asyncio.CancelledError):
        async with artifacts._script_save_lock("object"):
            pytest.fail("取消时不应进入保存段")
    assert opened.pop().close.call_count == 1
    assert cancelling.call_count == 1


def test_save_entry_serializes_real_processes_and_rejects_stale_version(tmp_path):
    """The actual save entry, not just its lock helper, fences stale writers."""
    from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as artifacts
    children = []
    probe = tmp_path / "save_entry_probe.py"
    SUB_ID = str(uuid4())
    (tmp_path / "current").write_bytes(b"old")
    import time
    probe.write_text('''import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as a

import time
ROOT = Path(os.environ["WSF1043_SAVE_PROBE_TMP"])
LABEL = os.environ["WSF1043_SAVE_PROBE_LABEL"]
SUB = os.environ["WSF1043_SAVE_PROBE_SUB_ID"]
OB = f"web-tests/PR-lock/sub-functions/{SUB}/test-script.py"
STATE = {"value": b"old"}
READS = []
WRITES = []


def read(name):
    assert name == OB
    current = (ROOT / "current").read_bytes()
    READS.append(current)
    (ROOT / f"{LABEL}-read").write_text(a._content_version(current), encoding="utf-8")
    return current


def write(*, object_name, data, content_type):
    assert object_name == OB and content_type == "text/plain"
    time.sleep(0.4)
    WRITES.append(data)
    (ROOT / "current").write_bytes(data)
    with (ROOT / "writes.txt").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"label": LABEL, "content": data.decode()}) + "\\n")
        stream.flush()


class Session:
    def __init__(self):
        self.sub_query = False
        self.rollbacks = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, _statement):
        if not self.sub_query:
            self.sub_query = True
            sub = SimpleNamespace(id=UUID(SUB), project_id=uuid4(), display_name="锁集成")
        else:
            sub = SimpleNamespace(id=uuid4(), file_size=3, object_name=OB)
        from unittest.mock import Mock
        return Mock(scalar_one_or_none=Mock(return_value=sub))

    async def rollback(self):
        self.rollbacks += 1

    async def refresh(self, _attachment):
        pass


async def main():
    a.tempfile.gettempdir = lambda: str(ROOT)
    a.async_session_factory = Session
    a.select = lambda *_args: SimpleNamespace(where=lambda *_args: None)
    a.MinIOClient.download_file = read
    a.MinIOClient.upload_bytes = write
    async def register(*args):
        return {"web_test_id": str(uuid4())}
    a._register_web_suite = register
    (ROOT / f"{LABEL}-ready").write_text("ready", encoding="utf-8")
    result = await a.save_web_test_script.coroutine(
        sub_function_id=SUB,
        project_identifier="PR-lock",
        script_content=LABEL,
        expected_version=a._content_version(b"old"),
    )
    assert READS, "保存入口未核对旧版本"
    if result.get("success"):
        assert WRITES == [LABEL.encode()], "成功保存没有进入真实上传路径"
    else:
        assert not WRITES, "拒绝的保存不得上传脚本"
        assert result["code"] == "script_version_conflict", result
    result["read_before_save"] = True
    (ROOT / f"{LABEL}-result.json").write_text(json.dumps(result), encoding="utf-8")


asyncio.run(main())
''',
            encoding="utf-8",
    )
    environ = os.environ | {
        "WSF1043_SAVE_PROBE_TMP": str(tmp_path),
        "WSF1043_SAVE_PROBE_SUB_ID": SUB_ID,
    }
    project_root = Path(__file__).parents[2]
    from deeptutor.runtime.source_python import (
        configure_source_runtime, source_python_command,
    )
    configure_source_runtime(environ, project_root)
    children = [
        subprocess.Popen(
            source_python_command(project_root, [str(probe)]), cwd=str(project_root),
            env=environ | {"WSF1043_SAVE_PROBE_LABEL": label},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for label in ("first", "second")
    ]
    time.sleep(2)
    completion = time.monotonic() + 20
    while time.monotonic() < completion and any(child.poll() is None for child in children):
        time.sleep(0.05)
    outputs = []
    try:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            outputs.append((child.returncode, child.stdout.read(), child.stderr.read()))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
    assert all(child.returncode == 0 for child in children), outputs
    results = [
        json.loads((tmp_path / f"{label}-result.json").read_text(encoding="utf-8"))
        for label in ("first", "second")
    ]
    accepted = [r for r in results if r.get("success") is True]
    rejected = [r for r in results if r.get("success") is not True]
    writes = [
        json.loads(line)
        for line in (tmp_path / "writes.txt").read_text(encoding="utf-8").splitlines()
    ]
    assert len(accepted) == len(rejected) == len(writes) == 1, results
    assert rejected[0]["code"] == "script_version_conflict"
    assert rejected[0]["current_version"] == accepted[0]["content_version"]
    assert accepted[0]["content_version"] == artifacts._content_version(writes[0]["content"].encode())
    assert rejected[0]["current_version"] == artifacts._content_version(writes[0]["content"].encode())
    assert all(r["read_before_save"] for r in results), results
    assert all((tmp_path / f"{label}-read").is_file() for label in ("first", "second"))



@pytest.mark.parametrize("platform", ["nt", "posix"])
def test_script_lock_wait_deadline_and_sleeps(monkeypatch, tmp_path, platform):
    import msvcrt
    from deeptutor.testlab_backend.agents.web_mcp.tools import test_artifacts_tools as artifacts

    clock = iter([0.0, 0.05, 0.1])
    monkeypatch.setattr(artifacts.time, "monotonic", lambda: next(clock))
    sleeps = []
    monkeypatch.setattr(artifacts.time, "sleep", sleeps.append)
    monkeypatch.setattr(artifacts.os, "name", platform)
    monkeypatch.setattr(msvcrt, "locking", Mock(side_effect=OSError("held")))
    module = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock(side_effect=OSError("held")))
    monkeypatch.setitem(sys.modules, "fcntl", module)
    with pytest.raises(TimeoutError, match="等待脚本保存锁超时"):
        artifacts._acquire_script_lock(BytesIO(), deadline=0.1)
    assert sleeps == [0.05, 0.05]


def test_platform_dataset_connection_failure_is_not_target_unreachable():
    from deeptutor.testlab_backend.services.web_case_runner import _classify_failure

    stats = {"failures": 0, "errors": 1}
    output = "utils.runtime_store.RuntimeStoreError: platform GET /datasets 连接失败 (WEBTEST_PLATFORM_URL)"
    assert _classify_failure(output, stats, False, 1) == "env_config"


def _record_owned_process_identity(pid_path: Path) -> None:
    """Record the two owned processes' creation identity before cancellation."""
    import json
    import psutil

    processes = []
    for line in pid_path.read_text(encoding="utf-8").splitlines():
        process = psutil.Process(int(line))
        processes.append({"pid": process.pid, "create_time": process.create_time()})
    assert len(processes) == 2, f"expected pytest and descendant identities: {processes}"
    pid_path.with_name(pid_path.stem + "-identity.json").write_text(
        json.dumps(processes), encoding="utf-8",
    )


def _assert_owned_processes_exited(pid_path: Path, evidence: list | None = None) -> None:
    pids = [int(line) for line in pid_path.read_text(encoding="utf-8").splitlines()]
    assert len(pids) == 2, f"expected pytest and descendant PIDs, got {pids!r}"
    import json
    import psutil

    core_path = pid_path.with_name(pid_path.stem + "-identity.json")
    recorded = None
    if core_path.is_file():
        recorded = {item["pid"]: item["create_time"] for item in json.loads(core_path.read_text(encoding="utf-8"))}
    if os.name == "nt":
        import win32api
        import win32con
        import win32event

        for pid in pids:
            import psutil

            try:
                process_info = psutil.Process(pid).as_dict(attrs=["create_time", "status", "cmdline"])
            except psutil.NoSuchProcess:
                continue
            if recorded is not None and abs(process_info["create_time"] - recorded[pid]) > 1e-6:
                # A different process owns this PID now; this is not evidence
                # that the owned descendant survived its Job cleanup.
                continue
            try:
                handle = win32api.OpenProcess(
                    win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION,
                    False, pid,
                )
            except OSError as exc:
                # An unopenable PID cannot be adopted or terminated by name;
                # the still-open handle case below remains strictly verified.
                if getattr(exc, "winerror", None) != 87:
                    raise AssertionError((pid, process_info, evidence)) from exc
                continue
            try:
                # PIDs can remain enumerable for a moment after process exit.
                # Native handle signalling, not Process(pid) construction, is
                # authoritative for the Job-owned descendant's lifetime.
                assert win32event.WaitForSingleObject(handle, 0) == win32con.WAIT_OBJECT_0, (
                    f"owned descendant PID {pid} has not signalled exit: {evidence}"
                )
            finally:
                handle.Close()
        return

    import psutil

    survivors = []
    for pid in pids:
        try:
            process = psutil.Process(pid)
            if recorded is not None and abs(process.create_time() - recorded[pid]) > 1e-6:
                continue
            if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                survivors.append(pid)
        except psutil.NoSuchProcess:
            pass
    assert not survivors, f"owned pytest descendants still alive: {survivors}"


@pytest.mark.asyncio
@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows Job acceptance")
async def test_real_pytest_process_timeout_retains_output_and_reclaims_descendant(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    marker = tmp_path / "descendant.log"
    pid_path = tmp_path / "owned-pids.txt"
    code = "import time; print('child-alive', flush=True); time.sleep(30)"
    subprocess_code = (
        "import json, os, pathlib, psutil, subprocess, sys, time\n"
        f"pids = pathlib.Path({str(pid_path)!r}).open('w')\n"
        "identities = []\n"
        "parent = psutil.Process()\n"
        "pids.write(str(parent.pid) + '\\n')\n"
        "pids.flush()\n"
        "identities.append({'pid': parent.pid, 'create_time': parent.create_time()})\n"
        f"child = subprocess.Popen([sys.executable, '-u', '-c', {code!r}], stdout=open({str(marker)!r}, 'w'))\n"
        "pids.write(str(child.pid))\n"
        "pids.close()\n"
        "identities.append({'pid': child.pid, 'create_time': psutil.Process(child.pid).create_time()})\n"
        f"pathlib.Path({str(pid_path.with_name('owned-pids-identity.json'))!r}).write_text(json.dumps(identities))\n"
        "print('pytest-progress', flush=True)\n"
        "time.sleep(30)\n"
    )
    probe = tmp_path / "pytest_timeout_probe.py"
    probe.write_text(subprocess_code, encoding="utf-8")
    from deeptutor.runtime.source_python import configure_source_runtime, source_python_command
    project_root = Path(__file__).parents[2]
    environ = {
        **os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path), "TMPDIR": str(tmp_path)
    }
    configure_source_runtime(environ, project_root)
    result = runner._run_pytest_process(
        source_python_command(project_root, [str(probe)]),
        cwd=tmp_path, env=environ,
        temp_dir=tmp_path, timeout=2, cancel=threading.Event(),
    )
    assert result == (None, True), (tmp_path / "pytest-output.log").read_text(encoding="utf-8")
    log = (tmp_path / "pytest-output.log").read_text(encoding="utf-8")
    assert "pytest-progress" in log
    # Closing the owning Job releases the descendant's log handle; the process
    # itself is not inferred from name or selected from ambient processes.
    with marker.open("ab"):
        pass
    assert "child-alive" in marker.read_text(encoding="utf-8")
    _assert_owned_processes_exited(pid_path)


@pytest.mark.asyncio
async def test_cancellation_reclaims_real_owned_process(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    spawned = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawned)
    cancel = __import__("threading").Event()
    cancel.set()
    env = {**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path), "TMPDIR": str(tmp_path)}
    with pytest.raises(asyncio.CancelledError):
        runner._run_pytest_process(
            [sys.executable, "-c", "print('must-not-run')"],
            cwd=tmp_path, env=env, temp_dir=tmp_path, timeout=5, cancel=cancel,
        )
    spawned.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows Job acceptance")
def test_real_cancel_thread_reclaims_owned_descendants(tmp_path):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    pid_path = tmp_path / "owned-pids.txt"
    script = (
        "import json, os, pathlib, psutil, subprocess, sys, time\n"
        f"pids = pathlib.Path({str(pid_path)!r}).open('w')\n"
        "identities = []\n"
        "parent = psutil.Process()\n"
        "pids.write(str(parent.pid) + '\\n')\n"
        "pids.flush()\n"
        "identities.append({'pid': parent.pid, 'create_time': parent.create_time()})\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])\n"
        "pids.write(str(child.pid))\n"
        "pids.close()\n"
        "identities.append({'pid': child.pid, 'create_time': psutil.Process(child.pid).create_time()})\n"
        f"pathlib.Path({str(pid_path.with_name('owned-pids-identity.json'))!r}).write_text(json.dumps(identities))\n"
        "time.sleep(30)\n"
    )
    probe = tmp_path / "owned_descendant_probe.py"
    probe.write_text(script, encoding="utf-8")
    cancel = threading.Event()
    done = threading.Event()
    finished = []
    from deeptutor.runtime.source_python import configure_source_runtime
    project_root = Path(__file__).parents[2]
    environ = os.environ.copy()
    configure_source_runtime(environ, project_root)

    def execute():
        try:
            from deeptutor.runtime.source_python import source_python_command
            runner._run_pytest_process(
                source_python_command(project_root, [str(probe)]),
                cwd=tmp_path, env=environ, temp_dir=tmp_path,
                timeout=30, cancel=cancel,
            )
        except BaseException as exc:
            finished.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=execute)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if pid_path.exists() and len(pid_path.read_text(encoding="utf-8").splitlines()) == 2:
            break
        threading.Event().wait(0.05)
    else:
        raise AssertionError("owned child did not start")
    cancel.set()
    assert done.wait(10), "blocking run did not finish its OS cleanup"
    assert isinstance(finished[0], asyncio.CancelledError), finished
    import psutil

    # A PID can be reassigned immediately after this run releases it. Check
    # creation identity below; pid_exists alone could flag another process.
    _assert_owned_processes_exited(pid_path)


@pytest.mark.asyncio
async def test_execute_cancellation_reclaims_real_descendant_before_recording(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    root = tmp_path / "webtest"
    root.mkdir()
    script = root / "cancel_probe.py"
    pid_path = tmp_path / "owned-pids.txt"
    started_path = tmp_path / "case-started.txt"
    # A child inherits stdout, as Allure/Java report generators do; cancellation
    # must terminate this descendant before committing the cancelled run.
    script.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        f"pids = pathlib.Path({str(pid_path)!r}).open('w')\n"
        "pids.write(str(os.getpid()) + '\\n')\n"
        "pids.flush()\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])\n"
        "pids.write(str(child.pid))\n"
        "pids.flush()\n"
        "sys.__stdout__.write('parent-started\\n')\n"
        "sys.__stdout__.flush()\n"
        f"pathlib.Path({str(started_path)!r}).write_text('started')\n"
        "time.sleep(30)\n", encoding="utf-8",
    )
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    monkeypatch.setattr(runner, "resolve_script", lambda _path: script)
    run = Mock(spec=["status", "error_message", "execution_config"])
    run.execution_config = {"execution_started": False, "owner": "local:test"}
    db = Mock(add=Mock(), commit=AsyncMock(), refresh=AsyncMock())
    monkeypatch.setattr(runner, "WebTestRun", Mock(return_value=run))
    monkeypatch.setenv("PYTEST_ADDOPTS", "-s")
    commit_states = []
    settles = runner._WindowsRunJob.settle

    def observed_settle(owned_job, *args, **kwargs):
        commit_states.append({"stage": "before_settle", "active": owned_job._active_processes()})
        try:
            result = settles(owned_job, *args, **kwargs)
            assert args[0].returncode is not None
            assert owned_job._handle is None
            commit_states.append({"stage": "settled"})
            return result
        except BaseException as exc:
            commit_states.append({"stage": "settle_error", "error": repr(exc),
                                  "cause": repr(exc.__cause__),
                                  "context": repr(exc.__context__)})
            raise

    monkeypatch.setattr(runner._WindowsRunJob, "settle", observed_settle)

    def observed_commit():
        if started_path.exists():
            try:
                _assert_owned_processes_exited(pid_path, commit_states)
            except BaseException as exc:
                import psutil

                for line in pid_path.read_text(encoding="utf-8").splitlines():
                    try:
                        commit_states.append(psutil.Process(int(line)).as_dict(
                            attrs=["pid", "name", "status", "create_time", "cmdline"],
                        ))
                    except psutil.NoSuchProcess:
                        commit_states.append({"pid": int(line), "gone": True})
                raise
            commit_states.append({"stage": "commit"})

    db.commit = AsyncMock(side_effect=observed_commit)
    task = asyncio.create_task(runner.execute_web_suite(
        db, Mock(id=uuid4(), identifier="PR-1"), Mock(id=uuid4(), script_path="cancel_probe.py", base_url="https://app.example"),
    ))
    for _ in range(100):
        await asyncio.sleep(0.05)
        committed = (
            runner.WebTestRun.call_count == 1
            and db.commit.await_count >= 1
            and started_path.exists()
            and pid_path.exists()
            and len(pid_path.read_text(encoding="utf-8").splitlines()) == 2
        )
        if committed:
            break
    else:
        failure = task.result() if task.done() and not task.cancelled() else "still running"
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise AssertionError(f"run registration did not commit; task={failure!r}")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=20)
    assert run.status == "cancelled"
    assert db.commit.await_count == 3, "登记 running、启动标记、取消结果均应已提交"
    assert commit_states[-1] == {"stage": "commit"}
    stub = next(item for item in db.add.call_args_list if item.args[0] is run)
    assert stub.args[0].status == "cancelled"
    log = next(root.rglob("pytest-output.log"))
    assert log.is_file()
    assert "parent-started" in log.read_text(encoding="utf-8")
    assert started_path.read_text(encoding="utf-8") == "started"
    _assert_owned_processes_exited(pid_path)


def test_posix_settle_uses_force_for_running_process_on_error(monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    process = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired(["pytest"], 0.1)
    monkeypatch.setattr(runner.time, "monotonic", Mock(side_effect=[
        0, 0.1, 20, 20.1, 21, 21.1, 30, 30.1, 30.2,
    ]))
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    killed = []
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(signal, "SIGTERM", 15, raising=False)
    monkeypatch.setattr(runner.os, "killpg", lambda pid, sig: killed.append((pid, sig)), raising=False)
    with pytest.raises(RuntimeError, match="进程树回收失败") as error:
        runner._settle_posix_process(process, force=False)
    assert isinstance(error.value.__cause__, RuntimeError)
    assert "POSIX 进程组回收超时" in str(error.value.__cause__)
    assert killed
    process.wait.assert_called_once_with(timeout=10)


@pytest.mark.parametrize("terminate", [False, True])
def test_windows_settle_closes_owned_handles_after_signal_check(monkeypatch, terminate):
    from deeptutor.testlab_backend.services.web_case_runner import _WindowsRunJob
    import deeptutor.testlab_backend.services.web_case_runner as runner

    job = _WindowsRunJob.__new__(_WindowsRunJob)
    job._job_api = Mock()
    job._api = Mock()
    job._handle = Mock()
    job._api.OpenProcess.return_value = Mock()
    job._con = Mock(SYNCHRONIZE=0x00100000, PROCESS_TERMINATE=1, WAIT_OBJECT_0=0)
    job._process_handles = {4321: Mock()}
    job._process_snapshot = Mock(return_value=(4321,))
    wait = Mock(return_value=0)
    monkeypatch.setitem(sys.modules, "win32event", Mock(WaitForSingleObject=wait))
    monkeypatch.setattr(runner.time, "monotonic", lambda: 0)
    with patch.object(job, "terminate"):
        job.settle(Mock(), True, terminate=terminate)
    assert job._handle is None
    assert job._process_handles == {}
    wait.assert_called_once()


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows Job acceptance")
def test_real_normal_exit_waits_for_owned_report_descendant(tmp_path):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    pid_path = tmp_path / "owned-pids.txt"
    script = (
        "import os, pathlib, subprocess, sys, time\n"
        f"pids = pathlib.Path({str(pid_path)!r}).open('w')\n"
        "pids.write(str(os.getpid()) + '\\n'); pids.flush()\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(2)'])\n"
        "pids.write(str(child.pid)); pids.close()\n"
    )
    started = time.monotonic()
    result = runner._run_pytest_process(
        [sys.executable, "-u", "-c", script], cwd=tmp_path, env=os.environ.copy(),
        temp_dir=tmp_path, timeout=30, cancel=threading.Event(),
    )
    assert result == (0, False)
    assert time.monotonic() - started >= 1.5
    _assert_owned_processes_exited(pid_path)


def test_windows_assignment_failure_reclaims_suspended_process_before_close():
    from deeptutor.testlab_backend.services.web_case_runner import _WindowsRunJob

    job = _WindowsRunJob.__new__(_WindowsRunJob)
    job._job_api = Mock()
    job._api = Mock()
    job._process_api = Mock()
    job._handle = Mock()
    job._process_handles = {}
    job._con = Mock(
        SYNCHRONIZE=0x00100000,
        PROCESS_TERMINATE=0x0001,
        THREAD_SUSPEND_RESUME=0x0002,
    )
    process_handle = 1234
    with patch("psutil.Process", side_effect=LookupError("process disappeared")), patch.object(
        job, "terminate"
    ) as terminate:
        with pytest.raises(LookupError, match="process disappeared"):
            job.assign_and_resume(process_handle, 4321)
    terminate.assert_called_once_with()


def test_windows_settle_allows_short_report_descendant_after_root_exit(monkeypatch):
    from deeptutor.testlab_backend.services.web_case_runner import _WindowsRunJob
    import deeptutor.testlab_backend.services.web_case_runner as runner

    job = _WindowsRunJob.__new__(_WindowsRunJob)
    job._job_api = Mock()
    job._api = Mock()
    job._handle = Mock()
    job._process_handles = {}
    job._con = Mock(
        SYNCHRONIZE=0x00100000,
        PROCESS_TERMINATE=0x0001,
        WAIT_OBJECT_0=0,
    )
    job._api.OpenProcess.return_value = report_handle = Mock()
    job._process_snapshot = Mock(side_effect=[(4321,), ()])
    wait = Mock(side_effect=[1, 0])
    monkeypatch.setitem(sys.modules, "win32event", Mock(WaitForSingleObject=wait))
    clock = iter([0, 0, 1])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    process = Mock()
    with patch.object(job, "terminate") as terminate, patch.object(job, "close") as close:
        job.settle(process, True, terminate=False)
        assert wait.call_args_list[0].args == (report_handle, 0)
        terminate.assert_not_called()
        close.assert_called_once_with()

        job._handle = Mock()
        job._process_handles = {}
        job._process_snapshot = Mock(return_value=())
        job.settle(process, True, terminate=True)
        terminate.assert_called_with()
        assert close.call_count == 2


@pytest.mark.asyncio
async def test_cancellation_callback_is_removed_after_normal_completion(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    owner = Mock()
    calls = {}

    def completed_process(*_args, **kwargs):
        calls["cancel"] = kwargs["cancel"]
        return 0, False

    monkeypatch.setattr(runner, "webtest_root", lambda: tmp_path)
    monkeypatch.setattr(runner, "_run_pytest_process", completed_process)
    monkeypatch.setattr(runner, "generate_single_file_report", lambda *_args: None)
    with patch.object(runner.asyncio, "current_task", return_value=owner):
        await runner._execute_pytest(
            Mock(identifier="PR-1"), script_abs=tmp_path / "test.py",
            base_url=None, headless=True,
        )
    callback = owner.add_done_callback.call_args.args[0]
    owner.remove_done_callback.assert_called_once_with(callback)
    callback(None)
    assert not calls["cancel"].is_set()


@pytest.mark.asyncio
async def test_real_normal_pytest_with_default_process_temp_and_junit(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    root = tmp_path / "webtest"
    root.mkdir()
    script = root / "test_one.py"
    script.write_text("def test_one():\n    assert True\n")
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    stripped = {
        key: value for key, value in os.environ.items()
        if key.upper() not in {"TEMP", "TMP", "TMPDIR", "PYTEST_ADDOPTS"}
    }
    monkeypatch.setattr(os, "environ", stripped)
    result = await runner._execute_pytest(
        Mock(identifier="PR-1"), script_abs=script,
        base_url=None, headless=True, timeout=30, run_identifier="WTR-real",
    )
    assert result["returncode"] == 0, result["output_text"]
    assert result["stats"]["total"] == 1
    assert result["passed"] == 1
    junit = root / "allure-reports" / "PR-1" / "WTR-real" / "junit.xml"
    assert junit.is_file()
    assert (root / "allure-results" / "PR-1" / "runtime" / "WTR-real" / "pytest-output.log").is_file()


@pytest.mark.asyncio
async def test_web_suite_records_and_returns_junit():
    from deeptutor.testlab_backend.services.web_case_runner import execute_web_suite

    web_test = Mock(script_path="suite.py", base_url="https://saved.example", id=uuid4())
    result = {
        "identifier": "WTR-test", "duration_ms": 1, "case_details": [],
        "failure_category": None, "stats": {"total": 1, "skipped": 0},
        "passed": 1, "failed": 0, "status": "completed", "report_path": None,
        "error_message": None, "output_text": "", "memory_hint": None,
        "midscene_hint": None, "timed_out": False,
        "junit_path": "allure-reports/PR-1/WTR-test/junit.xml",
    }
    db = Mock(add=Mock(), commit=AsyncMock(), refresh=AsyncMock(side_effect=lambda run: setattr(run, "id", uuid4())))
    with patch("deeptutor.testlab_backend.services.web_case_runner.resolve_script", return_value=Mock()), patch(
        "deeptutor.testlab_backend.services.web_case_runner._execute_pytest", new=AsyncMock(return_value=result)
    ):
        actual = await execute_web_suite(db, Mock(id=uuid4()), web_test)
    assert actual["junit_path"] == result["junit_path"]
    assert db.add.call_args.args[0].execution_config["junit_path"] == result["junit_path"]


@pytest.mark.asyncio
async def test_junit_download_is_bound_to_run_and_rejects_untrusted_path(tmp_path):
    from deeptutor.testlab_backend.api.v2 import reports
    from deeptutor.testlab_backend.models.web_test import WebTestRun

    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    run = Mock(spec=WebTestRun, project_id=project.id, identifier="WTR-valid",
               report_path=None,
               execution_config={"junit_path": "allure-reports/PR-1/WTR-valid/junit.xml"})
    output = tmp_path / "allure-reports" / "PR-1" / "WTR-valid" / "junit.xml"
    output.parent.mkdir(parents=True)
    output.write_text("<testsuite tests='1'/>", encoding="utf-8")
    db = AsyncMock()
    with patch.object(reports, "webtest_root", return_value=tmp_path), patch.object(
        reports, "_resolve_project", new=AsyncMock(return_value=project)
    ), patch.object(reports, "_get_run_any", new=AsyncMock(return_value=(run, "webtest"))):
        response = await reports.get_run_junit_report("PR-1", "run", "user", db)
        assert response.filename == "WTR-valid.xml"
        failed = Mock(spec=WebTestRun, project_id=project.id, identifier="WTR-valid",
                      report_path=None, execution_config={"junit_path": "../../outside.xml"})
        reports._get_run_any = AsyncMock(return_value=(failed, "webtest"))
        with pytest.raises(HTTPException) as error:
            await reports.get_run_junit_report("PR-1", "run", "user", db)
        assert error.value.status_code == 404


async def _report_http_client(run, kind, project, tmp_path):
    from fastapi import FastAPI
    from deeptutor.testlab_backend.api.v2 import reports
    from deeptutor.testlab_backend.config.database import get_db

    app = FastAPI()
    app.include_router(reports.router, prefix="/api/v2")
    db = Mock()
    if kind == "apitest":
        db.get = AsyncMock(side_effect=[run, None, None])
    else:
        db.get = AsyncMock(side_effect=[None, run, None])

    async def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    patches = (
        patch.object(reports, "webtest_root", return_value=tmp_path),
        patch.object(reports, "_resolve_project", new=AsyncMock(return_value=project)),
    )
    with patches[0], patches[1]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client


@pytest.mark.asyncio
async def test_junit_http_download_and_api_cross_type_rejection(tmp_path):
    from deeptutor.testlab_backend.models.api_test import APITestRun
    from deeptutor.testlab_backend.models.web_test import WebTestRun

    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    run_id = uuid4()
    web_run = Mock(
        spec=WebTestRun,
        id=run_id,
        project_id=project.id,
        identifier="WTR-valid",
        execution_config={"junit_path": "allure-reports/PR-1/WTR-valid/junit.xml"},
    )
    output = tmp_path / "allure-reports" / "PR-1" / "WTR-valid" / "junit.xml"
    output.parent.mkdir(parents=True)
    output.write_text("<testsuite tests='1'/>", encoding="utf-8")
    url = f"/api/v2/projects/PR-1/reports/runs/{run_id}/junit"

    async for client in _report_http_client(web_run, "webtest", project, tmp_path):
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == output.read_bytes()
        assert response.headers["content-type"].startswith("application/xml")
        assert "WTR-valid.xml" in response.headers["content-disposition"]

    api_run = Mock(spec=APITestRun, id=run_id, project_id=project.id)
    async for client in _report_http_client(api_run, "apitest", project, tmp_path):
        response = await client.get(url)
        assert response.status_code == 404
        assert response.json()["detail"] == "该测试类型不支持 JUnit 下载"
    # 即使统一查询错误映射为 webtest，也不能把 API 记录当 Web JUnit 发布。
    async for client in _report_http_client(api_run, "webtest", project, tmp_path):
        response = await client.get(url)
        assert response.status_code == 404
        assert response.json()["detail"] == "该次运行没有可用的 JUnit 报告"


class _StubResponse:
    def __init__(self, url, body, content_type):
        self.url = url
        self.status = 200
        self.headers = {"content-type": content_type}
        self._body = body

    def read(self, _limit=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def test_formal_evidence_http_distinguishes_not_loaded_and_failed_cases():
    xml = b'<testsuite tests="7" failures="7" errors="0" skipped="0"/>'
    seen = []

    class Transport:
        def open(self, request, timeout):
            seen.append((request.full_url, timeout))
            if request.full_url.endswith("/junit"):
                return _StubResponse(request.full_url, xml, "application/xml")
            if "/allure" in request.full_url:
                raise HTTPError(request.full_url, 404, "not loaded", {}, BytesIO(b"missing"))
            return _StubResponse(
                request.full_url,
                b'{"status": "failed", "has_junit": true}',
                "application/json",
            )

    result = _http_report_access({"id": "run-1"}, transport=Transport())
    assert all(url.endswith(expected) for (url, _), expected in zip(seen, ("run-1", "run-1/junit", "run-1/allure?download=true")))
    assert result["junit"]["parsed"]["failures"] == 7
    assert result["detail"]["has_junit"] is True
    assert result["allure"]["status"] == 404
    assert result["allure"]["body"] == "missing"
    assert "password=secret" not in str(result)


def test_independent_checks_separate_chain_results_and_reports():
    report = {
        "web_test_id": "current-suite",
        "tool_events": [{"name": "mcp__testlab_biz__run_webtest_suite", "is_error": False, "business_result": {"success": False, "identifier": "WTR-current"}}],
        "independent_reread": {
            "identifier": "WTR-current", "web_test_id": "current-suite",
            "total": 7, "passed": 0, "failed": 7, "skipped": 0, "report_file_exists": True,
            "junit_evidence": {"parsed": True, "tests": 7, "failures": 7, "errors": 0},
        },
        "http_access": {"junit": {"status": 404}, "allure": {"status": 200}},
    }
    checks = _independent_checks(report)
    assert checks == {
        "long_tool_has_non_error_result": True,
        "business_result_reported": True,
        "current_run_bound_to_invocation": True,
        "all_business_cases_passed": False,
        "independent_junit_matches_record": True,
        "allure_file_exists": True,
        "http_junit_available": False,
        "http_allure_available": True,
    }


def test_run_audit_never_falls_back_to_an_historical_identifier():
    from scripts.verify_wsf1043_formal_suite import _known_run_identifier

    legacy = {"expected_run_identifier": "WTR-20261114-390F75", "tool_events": []}
    assert _known_run_identifier(legacy) is None
    current = {
        **legacy,
        "tool_events": [{"name": "mcp__testlab_biz__run_webtest_suite", "business_result": {"identifier": "WTR-current"}}],
    }
    assert _known_run_identifier(current) == "WTR-current"
    report = {
        "web_test_id": "current-suite",
        "tool_events": [{"is_error": False, "business_result": {"identifier": "WTR-current"}}],
        "independent_reread": {"identifier": "WTR-old", "web_test_id": "other-suite"},
    }
    assert _independent_checks(report)["current_run_bound_to_invocation"] is False


@pytest.mark.parametrize("line", [
    "Page.goto: net::ERR_SSL_PROTOCOL_ERROR at https://10.99.135.249:50020/login",
    "net::ERR_WRONG_VERSION_NUMBER at http://example.test",
])
def test_tls_protocol_failure_is_target_configuration_not_business_bug(line):
    from deeptutor.testlab_backend.services.web_case_runner import FAILURE_SUGGESTIONS, _classify_failure

    category = _classify_failure(line, {"failures": 0, "errors": 7}, False, 1)
    assert category == "target_protocol"
    assert "不得冒称登录或被测业务 Bug" in FAILURE_SUGGESTIONS[category]


@pytest.mark.asyncio
async def test_script_protocol_loaded_by_real_web_agent_session():
    # The session is from the real :2026 worker run, not a source-code assertion.
    import json as json_module
    import zstandard
    from scripts.verify_2026_today_fix import dsh_session_tools

    session = Path("data/wsf1043_after_restart_20261117.json")
    if not session.is_file():
        pytest.skip("未指定真实 worker 会话；源码测试不可替代线上协议验收")
    record = json_module.loads(session.read_text(encoding="utf-8"))
    catalog = dsh_session_tools(record["dsh_session_id"], Path("data/dsh_runtime") / record["thread_id"])
    tools = {}
    for path in (Path(__file__).parents[2] / catalog["directory"]).glob("session*.jsonl*"):
        raw = zstandard.ZstdDecompressor().stream_reader(path.open("rb")).read() if path.name.endswith(".zstd") else path.read_bytes()
        for line in raw.decode("utf-8").splitlines():
            event = json_module.loads(line)
            if event.get("type") != "request/header":
                continue
            for tool in (event.get("data") or {}).get("header", {}).get("tools", []):
                if tool.get("name", "").endswith(("save_web_test_script", "get_artifact_content")):
                    tools[tool["name"]] = tool
    save = tools["mcp__testlab_biz__save_web_test_script"]
    assert "expected_version" in save["parameters"]["properties"]
    assert save["parameters"]["additionalProperties"] is False
    assert "修改已有脚本时必填" in save["parameters"]["properties"]["expected_version"]["description"]
    runtime = Path("data/dsh_runtime") / record["thread_id"]
    prompt = next(
        line.split("personaPrefixFile:", 1)[1].strip()
        for line in (runtime / "cordis.patch.yml").read_text(encoding="utf-8").splitlines()
        if "personaPrefixFile:" in line
    )
    assert Path(prompt).resolve() == (runtime / "agent_prompt.txt").resolve()


def test_probe_evidence_reads_only_sanitized_save_contract(monkeypatch, tmp_path):
    from scripts import verify_wsf1043_formal_suite as verification

    (tmp_path / "save.json").write_text(json.dumps([{
        "method": "POST", "url": "http://service.test/members?token=raw-secret",
        "status": 403, "response": {"message": "forbidden", "password": "raw-secret"},
    }]), encoding="utf-8")
    (tmp_path / "dom.html").write_text('<input type="password" value="raw-secret">', encoding="utf-8")
    (tmp_path / "unknown.json").write_text('{"password": "raw-secret"}', encoding="utf-8")
    (tmp_path / "status.txt").write_text("提示密码：raw-secret；操作未完成", encoding="utf-8")
    (tmp_path / "dialog.txt").write_text("确认启用该用户", encoding="utf-8")
    (tmp_path / "case-result.json").write_text(json.dumps({
        "name": "TC-001 创建平台管理员账号", "attachments": [
            {"name": "保存接口（脱敏）", "source": "save.json"},
            {"name": "保存接口（脱敏）-attachment.json", "source": "save.json"},
            {"name": "启用后登录提示", "source": "status.txt"},
            {"name": "启用确认弹窗正文", "source": "dialog.txt"},
            {"name": "失败现场DOM(http://service.test/members)", "source": "dom.html"},
            {"name": "任意JSON-attachment.json", "source": "unknown.json"},
            {"name": "目录穿越-attachment.json", "source": "../secret.json"},
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(verification, "run_results_dir", lambda *args, **kwargs: tmp_path)
    evidence = verification._probe_evidence("WTR-current")
    assert evidence["save_requests"] == [{
        "case": "TC-001 创建平台管理员账号",
        "requests": [{"method": "POST", "url": "http://service.test/members", "status": 403,
                      "response": {"message": "forbidden"}}],
    }] * 2
    assert evidence["failure_dom_present"] == ["TC-001 创建平台管理员账号"]
    assert {
        (item["name"], item["text"]) for item in evidence["attachments"]
        if item["name"] in {"启用后登录提示", "启用确认弹窗正文"}
    } == {("启用后登录提示", "提示密码：[REDACTED]；操作未完成"), ("启用确认弹窗正文", "确认启用该用户")}
    assert set(evidence["denied_attachment_names"]) == {"任意JSON-attachment.json", "目录穿越-attachment.json"}
    serialized = json.dumps(evidence, ensure_ascii=False)
    assert "raw-secret" not in serialized and "password" not in serialized


def test_probe_evidence_extracts_nested_sanitized_save_attachment(monkeypatch, tmp_path):
    from scripts import verify_wsf1043_formal_suite as verification

    (tmp_path / "save.json").write_text(json.dumps({
        "method": "PATCH", "url": "http://service.test/users/current", "status": 200,
    }), encoding="utf-8")
    result = {
        "name": "TC-006 编辑企业用户",
        "statusDetails": {"attachments": [{"name": "保存接口（脱敏）", "source": "save.json"}]},
    }
    (tmp_path / "nested-result.json").write_text(json.dumps(result), encoding="utf-8")
    monkeypatch.setattr(verification, "run_results_dir", lambda *args, **kwargs: tmp_path)
    evidence = verification._probe_evidence("WTR-current")
    assert evidence["save_requests"][0]["requests"][0]["status"] == 200
    assert evidence["status"] == "requires_agent_interpretation"


def test_healer_skill_contains_versioned_script_save_protocol():
    from deeptutor.testlab_backend.config.settings import settings

    prompt = Path(settings.web_mcp_skills_root) / "skills" / "healer" / "SKILL.md"
    if not prompt.is_file():
        prompt = Path(settings.web_mcp_skills_root) / "web_mcp" / "healer" / "SKILL.md"
    assert prompt.is_file(), f"缺少实际 web_agent healer 技能: {prompt}"
    text = prompt.read_text(encoding="utf-8")
    for phrase in ("content_version", "expected_version", "script_version_conflict", "禁止"):
        assert phrase in text
    text = (Path(settings.web_mcp_skills_root) / "web_mcp" / "generator" / "SKILL.md").read_text(encoding="utf-8")
    for phrase in ("content_version", "expected_version", "script_version_conflict", "不得直接用旧稿覆盖"):
        assert phrase in text


def test_healing_checks_separate_bounded_diagnosis_from_business_pass():
    from scripts.verify_wsf1043_formal_suite import _healing_checks

    report = {}
    checks, outcome = _healing_checks(report, [
        {"name": "mcp__testlab_biz__get_artifact_content", "is_error": False,
         "business_result": {"success": True, "attachment_id": "script", "content_version": "old"}},
    ], {"mcp__testlab_biz__get_artifact_content": 1, "skill": 1})
    assert outcome == "no_change_evidence_insufficient"
    assert all(checks.values())
    assert report["script_read_events"] == [{
        "attachment_id": "script", "content_version": "old",
    }]
    failed_write, outcome = _healing_checks({}, [
        {"name": "mcp__testlab_biz__save_web_test_script", "is_error": False,
         "business_result": {"success": False, "code": "script_version_conflict"}},
    ], {"mcp__testlab_biz__save_web_test_script": 1})
    assert not all(failed_write.values())
    assert outcome == "healing_incomplete"
    assert _healing_checks({}, [], {})[0]["business_results_non_error"] is False


def test_rejected_script_writes_require_a_subsequent_reread():
    from scripts.verify_wsf1043_formal_suite import _healing_checks

    write = {"name": "mcp__testlab_biz__save_web_test_script", "is_error": False,
             "source_event": {"time": 10},
             "business_result": {"success": False, "code": "script_version_required"}}
    read = {"name": "mcp__testlab_biz__get_artifact_content", "is_error": False,
            "source_event": {"time": 20},
            "business_result": {"success": True, "content_version": "current"}}
    checks, outcome = _healing_checks({}, [write, read], {})
    assert outcome == "save_rejected_no_rerun"
    assert checks["no_successful_save"] is False
    assert checks["save_rejected_and_reread"] is True
    checks, outcome = _healing_checks({}, [write], {})
    assert outcome == "healing_incomplete"
    assert checks["save_rejected_and_reread"] is False
    assert not all(checks.values())


def test_healing_checks_use_save_argument_and_actual_junit_completeness():
    from scripts.verify_wsf1043_formal_suite import _healing_checks

    def read(time, version):
        return {"name": "mcp__testlab_biz__get_artifact_content", "is_error": False,
                "source_event": {"time": time},
                "business_result": {"success": True, "content_version": version}}

    report = {"web_test_id": "suite-id", "expected_suite": "suite", "web_run": {
        "total": 7, "web_test_id": "suite-id", "junit_evidence": {"tests": 7},
    }}
    save = {"name": "mcp__testlab_biz__save_web_test_script", "is_error": False,
            "source_event": {"time": 2}, "arguments": {
                "expected_version": "old", "script_sha256": "new",
            }, "business_result": {
                "success": True, "content_version": "new",
                "web_test_id": "suite-id", "identifier": "suite",
            }}
    suite = {"name": "mcp__testlab_biz__run_webtest_suite", "is_error": False,
             "business_result": {"success": True, "identifier": "WTR-current"}}
    events = [read(1, "old"), save, read(3, "new"), suite]
    checks, outcome = _healing_checks(report, events, {})
    assert outcome == "saved_and_rerun"
    assert all(checks.values()), checks

    report["web_run"]["total"] = 1
    checks, _ = _healing_checks(report, events, {})
    assert checks["script_still_complete"] is False


@pytest.mark.parametrize("text,expected", [
    ("密码：raw-secret；操作未完成", "密码：[REDACTED]；操作未完成"),
    ("口令是 raw-secret，请重试", "口令是 [REDACTED]，请重试"),
])
def test_status_text_redacts_chinese_credential_shapes(text, expected):
    assert _redacted_text(text) == expected


def test_save_diagnostics_remove_query_and_only_keep_scalar_response():
    evidence = _sanitized_http_evidence([{
        "method": "post", "url": "https://service.example/users?token=raw-secret#frag",
        "status": 401, "response": {"code": 401, "message": "unauthorized", "password": "raw-secret"},
    }])
    assert evidence == [{
        "method": "POST", "url": "https://service.example/users", "status": 401,
        "response": {"code": 401, "message": "unauthorized"},
    }]
    _redact_account_arguments(evidence)
    assert "raw-secret" not in str(evidence)
    from xml.etree.ElementTree import ParseError
    with pytest.raises(ParseError):
        _parse_junit_bytes(b"<not-xml")


def test_redirect_only_allows_same_origin():
    from scripts.verify_wsf1043_formal_suite import _SameOriginRedirect
    from urllib.request import Request

    handler = _SameOriginRedirect()
    with pytest.raises(RuntimeError, match="跨源重定向"):
        handler.redirect_request(Request("http://localhost:3782/report"), None, 302, "", {}, "http://example.com/report")


def _load_order_case_for_offline_guard(monkeypatch):
    """加载真实订单辅助函数，但不导入认证夹具或启动浏览器。"""
    import importlib.util
    from types import ModuleType

    utils_module = sys.modules.get("utils")
    if utils_module is None:
        utils_module = ModuleType("utils")
        utils_module.__path__ = []
        monkeypatch.setitem(sys.modules, "utils", utils_module)
    session = ModuleType("utils.platform_admin_session")
    for name in (
        "open_platform_page", "platform_admin_context", "platform_admin_page",
        "platform_admin_state", "verify_platform_admin_role",
    ):
        setattr(session, name, None)
    runtime = ModuleType("utils.runtime_store")
    runtime.runtime_get = lambda _key: None
    monkeypatch.setitem(sys.modules, "utils.platform_admin_session", session)
    monkeypatch.setitem(sys.modules, "utils.runtime_store", runtime)
    path = Path(__file__).resolve().parents[2] / (
        "backend/workspace/webtest/tests/PR-1/WT-20261205-4055/test_case.py"
    )
    spec = importlib.util.spec_from_file_location("offline_order_owned_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, path


def _fake_owned_option(module, owned, monkeypatch, *, direct_code=False):
    option = Mock()
    option_text = owned["name"] + (f" {owned['enterprise_code']}" if direct_code else "")
    option.inner_text.return_value = option_text
    option.count.return_value = 1
    options = Mock()
    options.filter.return_value = option
    page = Mock()
    page.get_by_role.return_value = options
    control = Mock(value="", text="")

    def select_option():
        control.value = owned["name"]
        control.text = owned["name"]
    option.click.side_effect = select_option

    class Expectation:
        def __init__(self, target):
            self.target = target

        def to_have_count(self, expected):
            assert self.target.count() == expected

        def to_have_value(self, pattern):
            assert pattern.search(self.target.value)

        def to_contain_text(self, pattern):
            assert pattern.search(self.target.text)

    monkeypatch.setattr(module, "expect", lambda target: Expectation(target))
    return page, control, option


def test_order_modal_observes_options_before_opening_and_reuses_bound_evidence(monkeypatch):
    module, path = _load_order_case_for_offline_guard(monkeypatch)
    source = path.read_text(encoding="utf-8")
    case_start = source.index("def test_wsf1027_tc006_owned_enterprise_order_entry_and_persistence(")
    listener = source.index('page.on("response", option_observer)', case_start)
    opening = source.index('open_platform_page(page, base_url, "/orders", "订单管理")', case_start)
    assert listener < opening, "监听器必须早于订单页首次导航，不能错过首屏或弹窗企业响应"
    unbind = source.index('page.remove_listener("response", option_observer)', case_start)
    assert opening < unbind, "订单页加载期间必须保留同一监听器"

    owned = {"enterprise_code": "qa-owned-code", "name": "Owned QA", "username": "qa-user"}
    observations = [({"path": "/api/enterprise", "method": "GET", "status": 200},
                     [{"ids": ["owned-id"]}])]
    page, control, option = _fake_owned_option(module, owned, monkeypatch)
    bound = module._select_owned_enterprise(
        page, control, owned, None, True, observations=observations,
    )
    assert bound == "owned-id"
    option.click.assert_called_once_with()
    page.on.assert_not_called(), "共享observations已含弹窗首次GET，不得再丢失前置证据"


def test_order_option_without_code_evidence_still_refuses_name_only_click(monkeypatch):
    from contextlib import nullcontext

    module, _ = _load_order_case_for_offline_guard(monkeypatch)
    owned = {"enterprise_code": "qa-owned-code", "name": "Owned QA", "username": "qa-user"}
    page, control, option = _fake_owned_option(module, owned, monkeypatch)
    empty_lookup = SimpleNamespace(
        request=SimpleNamespace(method="GET"),
        url="https://service.example/api/enterprise?keyword=qa-owned-code",
        status=200,
        json=lambda: {"data": []},
    )
    page.expect_response.return_value = nullcontext(SimpleNamespace(value=empty_lookup))
    with pytest.raises(AssertionError, match="没有自有code绑定证据"):
        module._select_owned_enterprise(
            page, control, owned, "member-id", True, observations=[],
        )
    option.click.assert_not_called()
    control.click.assert_called_once_with()
    control.fill.assert_has_calls([call(""), call("qa-owned-code")])
    lookup_predicate = page.expect_response.call_args.args[0]
    assert lookup_predicate(empty_lookup)

    page, control, option = _fake_owned_option(module, owned, monkeypatch, direct_code=True)
    assert module._select_owned_enterprise(
        page, control, owned, "member-id", True, observations=[],
    ) == "member-id"
    option.click.assert_called_once_with()


@pytest.mark.skipif(os.name != "nt", reason="Windows pytest process ownership")
def test_empty_process_exit_retains_launch_evidence_without_secrets(monkeypatch, tmp_path):
    from deeptutor.testlab_backend.services import web_case_runner as runner

    process = Mock(_handle=432, pid=8765)
    process.wait.return_value = 5

    class Job:
        def open(self):
            pass

        def assign_and_resume(self, handle, pid):
            assert (handle, pid) == (432, 8765)

        def settle(self, proc, assigned, *, terminate):
            assert proc is process
            assert assigned is True
            assert terminate is False

    monkeypatch.setattr(runner, "_WindowsRunJob", Job)
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=process))
    env = {
        "WEBTEST_PLATFORM_TOKEN": "not-to-be-logged",
        "PYTEST_ADDOPTS": "--basetemp=diagnostic",
        "PYTHONPATH": "project-root",
    }
    assert runner._run_pytest_process(
        ["python", "-m", "pytest", "suite.py"], cwd=tmp_path, env=env,
        temp_dir=tmp_path, timeout=30, cancel=threading.Event(),
    ) == (5, False)
    records = [json.loads(line) for line in
               (tmp_path / "pytest-runner.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [record["event"] for record in records] == [
        "launch", "spawned", "assigned_and_resumed", "process_exit",
    ]
    assert records[0]["command"] == ["python", "-m", "pytest", "suite.py"]
    assert records[0]["control_env"]["PYTEST_ADDOPTS"] == "--basetemp=diagnostic"
    assert "WEBTEST_PLATFORM_TOKEN" not in (tmp_path / "pytest-runner.jsonl").read_text(encoding="utf-8")
    assert records[-1]["returncode"] == 5
    assert records[-1]["pytest_output_bytes"] == 0


def test_empty_process_failure_explains_missing_output_and_raw_exit_code():
    from deeptutor.testlab_backend.services.web_case_runner import _pytest_failure_message

    message = _pytest_failure_message("", 5)
    assert "5" in message
    assert "未产生标准输出或标准错误" in message
    assert "pytest-runner.jsonl" in message
    assert _pytest_failure_message("raw pytest collection error", 4) == "raw pytest collection error"
    assert _pytest_failure_message("", 0) is None
