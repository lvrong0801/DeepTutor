import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

pytestmark = pytest.mark.asyncio

from deeptutor.testlab_backend.services import web_case_runner as runner


COLLECTED = [
    {"case_name": "test_super_admin_login_success", "node_id": "suite/test_login.py::test_super_admin_login_success"},
    {"case_name": "test_super_admin_login_success", "node_id": "suite/test_login.py::test_super_admin_login_success[second-account]"},
    {"case_name": "test_login_wrong_password", "node_id": "suite/test_login.py::test_login_wrong_password"},
    {"case_name": "test_login_empty_password", "node_id": "suite/test_login.py::test_login_empty_password"},
]


def test_single_prerequisite_keeps_only_all_positive_parameter_nodes():
    selected = runner.resolve_test_selection(COLLECTED, "super_admin_login_success")
    assert selected["selected_cases"] == ["test_super_admin_login_success"]
    assert selected["resolved_cases"] == [case["node_id"] for case in COLLECTED[:2]]
    assert "wrong_password" not in str(selected)
    assert "empty_password" not in str(selected)


@pytest.mark.parametrize("value", [
    "", " ", 123, "a.py::test_login", "test_login or test_logout",
    "test_login[account]", "./test_login.py::test_login", "suite/test.py", "a-b",
])
def test_invalid_case_names_do_not_fallback(value):
    with pytest.raises(ValueError):
        runner.normalize_case_name(value)
    with pytest.raises(ValueError):
        runner.resolve_test_selection(COLLECTED, value)


def test_zero_match_fails_closed():
    with pytest.raises(ValueError, match="实际为 0 个"):
        runner.resolve_test_selection(COLLECTED, "missing")


def test_exact_and_short_name_ambiguity_fails_closed():
    ambiguous = [
        {"case_name": "test_super_admin_login_success", "node_id": "suite/test_login.py::test_super_admin_login_success"},
        {"case_name": "super_admin_login_success", "node_id": "suite/test_login.py::super_admin_login_success"},
    ]
    with pytest.raises(ValueError, match="实际为 2 个"):
        runner.resolve_test_selection(ambiguous, "super_admin_login_success")


def test_invalid_collected_metadata_fails_closed():
    with pytest.raises(ValueError, match="可信且唯一"):
        runner.resolve_test_selection([{"case_name": None, "node_id": None}], "test_login")


async def test_collection_uses_owned_process_and_returns_real_junit_nodes(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    script = root / "suite" / "test_login.py"
    script.parent.mkdir(parents=True)
    script.write_text("# isolated dummy suite; never a user suite", encoding="utf-8")
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    observed = {}

    def collect(cmd, **kwargs):
        observed["kwargs"] = kwargs
        observed["command"] = cmd
        # Mirror pytest's node-id producer, without starting any process.
        (kwargs["temp_dir"] / "collected.json").write_text(json.dumps([
            "suite/test_login.py::test_super_admin_login_success",
            "suite/test_login.py::test_login_wrong_password",
        ]), encoding="utf-8")
        (kwargs["temp_dir"] / "pytest-output.log").write_text("2 tests collected", encoding="utf-8")
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=collect):
        result = await runner.collect_webtest_cases(script)
    command = observed["command"]
    assert observed["kwargs"]["cwd"] == root and observed["kwargs"]["timeout"] == 60
    assert "--collect-only" in command and str(script) in command
    assert [item["case_name"] for item in result] == [
        "test_super_admin_login_success", "test_login_wrong_password",
    ]
    assert all(item["node_id"].startswith("suite/test_login.py::") for item in result)


async def test_failed_collection_does_not_create_running_record(tmp_path, monkeypatch):
    script = tmp_path / "suite.py"
    script.write_text("# dummy", encoding="utf-8")
    db = Mock(add=Mock(), commit=AsyncMock())
    with patch.object(runner, "resolve_script", return_value=script), patch.object(
        runner, "collect_webtest_cases", new=AsyncMock(side_effect=ValueError("collection failed")),
    ):
        result = await runner.execute_web_suite(
            db, Mock(id=uuid4()), Mock(script_path="suite.py", base_url=None, id=uuid4()),
            execution_config={"cases": {"selected_cases": ["test_success"]}},
        )
    assert result["status"] == "error" and result["cases_fabricated"] is False
    db.commit.assert_not_awaited()
    db.add.assert_not_called()


async def _execute_dummy(root, selected_nodes):
    project = SimpleNamespace(identifier="PR-offline")

    def execute(cmd, **kwargs):
        from xml.sax.saxutils import quoteattr
        output = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))
        rows = []
        for node in selected_nodes:
            name = node.split("::", 1)[1]
            classname = node.split("::", 1)[0].removesuffix(".py").replace("/", ".")
            rows.append(f"<testcase classname={quoteattr(classname)} name={quoteattr(name)} />")
        Path(output).write_text(
            '<testsuite tests="{}" failures="0" errors="0" skipped="0" time="0.01">{}</testsuite>'.format(
                len(rows), "".join(rows),
            ), encoding="utf-8",
        )
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=execute) as process:
        result = await runner._execute_pytest(
            project, script_abs=root / "suite" / "test_login.py", base_url=None,
            headless=True, timeout=60, run_identifier="WTR-offline",
            selection={
                "selection_mode": "single_case",
                "requested_case_name": "super_admin_login_success",
                "selected_case_name": "test_super_admin_login_success",
                "selected_cases": ["test_super_admin_login_success"],
                "resolved_cases": selected_nodes,
                "resolved_case_count": len(selected_nodes),
            },
        )
    return result, process.call_args.args[0]


async def test_selected_execution_and_junit_match_exact_parameterized_nodes(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    (root / "suite").mkdir(parents=True)
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    selected_nodes = [case["node_id"] for case in COLLECTED[:2]]
    result, command = await _execute_dummy(root, selected_nodes)
    pytest_index = command.index("pytest")
    quiet_index = command.index("-q")
    assert command[pytest_index + 1:command.index(f"--rootdir={root}")] == selected_nodes
    assert "--junit-family=xunit1" not in command[:quiet_index]
    assert "--collect-only" not in command and str(root / "suite" / "test_login.py") not in command
    assert result["passed"] == 2
    assert all("wrong_password" not in node for node in result["selection"]["resolved_cases"])


async def test_junit_with_unselected_negative_case_is_rejected(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    (root / "suite").mkdir(parents=True)
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    selection = runner.resolve_test_selection(COLLECTED, "super_admin_login_success")
    positive_nodes = list(selection["resolved_cases"])
    selection["resolved_cases"] = [COLLECTED[2]["node_id"]]
    selection["resolved_case_count"] = 1
    selection["requested_case_name"] = "login_wrong_password"
    selection["selected_case_name"] = "test_login_wrong_password"
    selection["selected_cases"] = ["test_login_wrong_password"]


    def execute(cmd, **kwargs):
        from xml.sax.saxutils import quoteattr
        output = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml=")))
        requested = positive_nodes + [COLLECTED[2]["node_id"]]
        output.write_text(
            '<testsuite tests="{}" failures="0" errors="0" skipped="0">{}</testsuite>'.format(
                len(requested), "".join(
                    f"<testcase classname=\"suite.test_login\" name={quoteattr(node.split('::', 1)[1])} />"
                    for node in requested
                ),
            ), encoding="utf-8",
        )
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=execute):
        with pytest.raises(RuntimeError, match="实际执行用例与已解析选择不一致"):
            await runner._execute_pytest(
                SimpleNamespace(identifier="PR-offline"),
                script_abs=root / "suite" / "test_login.py", base_url=None,
                headless=True, timeout=60, run_identifier="WTR-extra-negative",
                selection=selection,
            )


async def test_real_pytest_collects_then_executes_only_selected_dummy(tmp_path, monkeypatch):
    """Exercise the real controlled pytest chain in a disposable workspace."""
    import asyncio

    root = tmp_path / "webtest"
    script = root / "suite" / "test_login.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('account', ['first', 'second'])\n"
        "def test_super_admin_login_success(account):\n"
        "    assert account\n"
        "def test_login_wrong_password():\n"
        "    raise AssertionError('negative prerequisite must not execute')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    # This test uses the project's real Windows base-interpreter bootstrap;
    # the production runner must not lose the project venv in its child.
    collected = await asyncio.wait_for(runner.collect_webtest_cases(script), timeout=60)
    selection = runner.resolve_test_selection(collected, "test_super_admin_login_success")
    result = await asyncio.wait_for(runner._execute_pytest(
        SimpleNamespace(identifier="PR-offline"), script_abs=script, base_url=None,
        headless=True, timeout=30, run_identifier="WTR-real-offline", selection=selection,
    ), timeout=40)
    assert selection["resolved_case_count"] == 2
    assert result["stats"]["total"] == 2 and result["passed"] == 2
    assert {
        case["name"] for case in result["case_details"]
    } == {"test_super_admin_login_success[first]", "test_super_admin_login_success[second]"}


async def test_collection_cancellation_waits_for_owned_process_cleanup(tmp_path, monkeypatch):
    script = tmp_path / "test_login.py"
    monkeypatch.setattr(runner, "webtest_root", lambda: tmp_path)
    import asyncio
    cleanup = asyncio.Event()

    def hanging(_cmd, **kwargs):
        kwargs["cancel"].wait(timeout=5)
        cleanup.set()
        return None, False

    with patch.object(runner, "_run_pytest_process", side_effect=hanging):
        task = asyncio.create_task(runner.collect_webtest_cases(script))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cleanup.is_set()


async def test_default_suite_command_stays_full_without_collection(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    root.mkdir()
    script = root / "dummy.py"
    monkeypatch.setattr(runner, "webtest_root", lambda: root)

    def execute(cmd, **kwargs):
        Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))).write_text(
            '<testsuite tests="0" failures="0" errors="0" skipped="0" />', encoding="utf-8",
        )
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=execute) as process:
        result = await runner._execute_pytest(
            Mock(identifier="PR-offline"), script_abs=script, base_url=None,
            headless=True, timeout=60, run_identifier="WTR-full",
        )
    command = process.call_args.args[0]
    assert str(script) in command and "-k" not in command and "--collect-only" not in command
    assert result["selection"] == {"selection_mode": "full_suite", "selected_cases": []}


@pytest.mark.parametrize("value", ["", "a.py::test_login", "test_login or test_logout", 123])
async def test_agent_rejects_invalid_selection_before_lookup_or_execution(value):
    from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import run_webtest_suite

    with patch.object(runner, "execute_web_suite", new=AsyncMock()) as execute:
        result = await run_webtest_suite.coroutine(str(uuid4()), case_name=value)
    assert result["success"] is False and result["cases_fabricated"] is False
    execute.assert_not_awaited()


def test_collector_rejects_other_suite_nodes(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "webtest_root", lambda: tmp_path)
    with pytest.raises(ValueError, match="不属于当前套件"):
        runner._collected_case("other/test_other.py::test_other", tmp_path / "suite" / "test_login.py")


@pytest.mark.parametrize("node", [
    "suite/test_login.py::TestLogin::test_success",
    "suite/test_login.py::test_success[param]unexpected",
    "suite/test_login.py::",
])
def test_collector_rejects_unsupported_or_malformed_nodes(tmp_path, monkeypatch, node):
    monkeypatch.setattr(runner, "webtest_root", lambda: tmp_path)
    with pytest.raises(ValueError):
        runner._collected_case(node, tmp_path / "suite" / "test_login.py")


@pytest.mark.parametrize("payload", [None, [], ["suite/test_login.py::test_success", 123]])
async def test_missing_or_invalid_collection_evidence_fails_closed(tmp_path, monkeypatch, payload):
    root = tmp_path / "webtest"
    script = root / "suite" / "test_login.py"
    script.parent.mkdir(parents=True)
    script.write_text("# isolated dummy", encoding="utf-8")
    monkeypatch.setattr(runner, "webtest_root", lambda: root)

    def collect(_cmd, **kwargs):
        if payload is not None:
            (kwargs["temp_dir"] / "collected.json").write_text(json.dumps(payload), encoding="utf-8")
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=collect):
        with pytest.raises(ValueError, match="收集|用例"):
            await runner.collect_webtest_cases(script)


async def test_collection_probe_uses_private_name_and_specific_temp_path(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    script = root / "suite" / "test_login.py"
    script.parent.mkdir(parents=True)
    script.write_text("# isolated dummy", encoding="utf-8")
    monkeypatch.setattr(runner, "webtest_root", lambda: root)

    def collect(_cmd, **kwargs):
        assert _cmd[-1] == runner._collection_probe_module()
        assert kwargs["env"]["PYTHONPATH"].split(__import__("os").pathsep)[0] == str(kwargs["temp_dir"])
        assert not (script.parent / "collection_probe.py").exists()
        (kwargs["temp_dir"] / "collected.json").write_text(json.dumps([
            "suite/test_login.py::test_success",
        ]), encoding="utf-8")
        return 0, False

    with patch.object(runner, "_run_pytest_process", side_effect=collect):
        result = await runner.collect_webtest_cases(script)
    assert [case["case_name"] for case in result] == ["test_success"]


@pytest.mark.parametrize("selection", [
    {"selection_mode": "single_case", "selected_case_name": None},
    {"selection_mode": "single_case", "requested_case_name": "other",
     "selected_case_name": "test_success"},
    {"selection_mode": "full_suite", "resolved_cases": ["suite/test_login.py::test_success"]},
    {"selection_mode": "unknown"},
])
async def test_tampered_selection_never_starts_pytest(tmp_path, monkeypatch, selection):
    root = tmp_path / "webtest"
    script = root / "suite" / "test_login.py"
    script.parent.mkdir(parents=True)
    monkeypatch.setattr(runner, "webtest_root", lambda: root)
    with patch.object(runner, "_run_pytest_process") as process:
        with pytest.raises(ValueError):
            await runner._execute_pytest(
                SimpleNamespace(identifier="PR-isolated"), script_abs=script,
                base_url=None, headless=True, selection=selection,
            )
    process.assert_not_called()


async def test_single_case_commits_preserve_owner_and_selection_evidence(tmp_path, monkeypatch):
    selected = runner.resolve_test_selection(COLLECTED, "test_super_admin_login_success")
    monkeypatch.setattr(runner, "collect_webtest_cases", AsyncMock(return_value=COLLECTED))
    execution = {
        "identifier": "WTR-isolated", "selection": selected,
        "stats": {"total": 2, "skipped": 0}, "passed": 2, "failed": 0,
        "duration_ms": 1, "case_details": [], "failure_category": None,
        "junit_path": "isolated/junit.xml", "status": "completed",
        "error_message": None, "output_text": "", "memory_hint": None,
        "midscene_hint": None, "timed_out": False,
    }
    db = Mock(add=Mock(), commit=AsyncMock(), refresh=AsyncMock(
        side_effect=lambda run: setattr(run, "id", uuid4()),
    ))
    with patch.object(runner, "resolve_script", return_value=tmp_path / "suite.py"), patch.object(
        runner, "_execute_pytest", new=AsyncMock(return_value=execution),
    ) as execute, patch.object(runner, "generate_single_file_report", return_value="isolated.html"):
        result = await runner.execute_web_suite(
            db, SimpleNamespace(id=uuid4(), identifier="PR-isolated"),
            SimpleNamespace(script_path="suite.py", base_url=None, id=uuid4(), identifier="WT-isolated"),
            execution_config={"cases": {"selected_cases": ["test_super_admin_login_success"]}},
        )
    config = db.add.call_args.args[0].execution_config
    assert db.commit.await_count == 3
    assert config["owner"] == runner._LOCAL_OWNER
    assert config["execution_started"] is True
    assert config["resolved_cases"] == selected["resolved_cases"]
    assert execute.await_args.kwargs["selection"] == selected
    assert result["total"] == result["passed"] == 2
    assert result["selection_mode"] == "single_case"


async def test_tool_returns_failed_selection_instead_of_fabricating_full_suite():
    from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import run_webtest_suite

    identifier = uuid4()
    session = AsyncMock()
    session.get = AsyncMock(side_effect=[
        SimpleNamespace(
            id=identifier, project_id=uuid4(), script_language="python",
            script_path="suite.py", base_url=None,
        ),
        SimpleNamespace(),
    ])
    aggregate = AsyncMock()
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools.async_session_factory"
    ) as factory, patch.object(
        runner, "resolve_script", return_value=Path("suite.py"),
    ), patch.object(
        runner, "_resolve_selection", new=AsyncMock(side_effect=ValueError("同名选择有歧义")),
    ), patch(
        "deeptutor.testlab_backend.services.test_execution_aggregation.execute_web_suites", aggregate,
    ):
        factory.return_value.__aenter__.return_value = session
        result = await run_webtest_suite.coroutine(
            str(identifier), case_name="test_super_admin_login_success",
        )
    assert result["success"] is False and result["execution_started"] is False
    assert result["selection_mode"] == "single_case"
    assert result["selected_cases"] == ["test_super_admin_login_success"]
    assert result["cases_fabricated"] is False and "歧义" in result["error"]
    aggregate.assert_not_awaited()
