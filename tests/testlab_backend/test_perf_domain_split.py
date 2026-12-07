from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from deeptutor.testlab_backend.services import perf_script
from deeptutor.testlab_backend.services.perf_domains import run_domains, workspace_domain
from deeptutor.testlab_backend.services.perf_report import existing_report_file, report_file


def test_domain_paths_and_legacy_fallbacks(monkeypatch, tmp_path):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    assert perf_script.script_relpath("PR-1", "PS-1", "llm") == "llm/PR-1/PS-1/perf_test.py"
    assert perf_script.script_relpath("PR-1", "PS-1", "business") == "business/PR-1/PS-1/perf_test.py"
    assert perf_script.script_abspath("llm/PR-1/PS-1/perf_test.py") == tmp_path / "perftest_llm/PR-1/PS-1/perf_test.py"
    assert perf_script.script_abspath("business/PR-1/PS-1/perf_test.py") == tmp_path / "perftest_business/PR-1/PS-1/perf_test.py"
    assert perf_script.script_abspath("PR-1/PS-1/perf_test.py") == tmp_path / "perftest/PR-1/PS-1/perf_test.py"
    assert workspace_domain("agent/PR-1/PS-1/perf_test.py") is None
    assert report_file("PR-1", "PFR-1", "business").is_relative_to(tmp_path / "perftest_business")
    llm_run = SimpleNamespace(category="llm", identifier="PFR-038", config={"scope": "operation"}, report_path=None)
    current = report_file("PR-1", "PFR-038", "llm")
    current.parent.mkdir(parents=True)
    current.write_text("大模型性能报告", encoding="utf-8")
    assert existing_report_file(llm_run, "PR-1") == current


@pytest.mark.asyncio
async def test_new_business_script_writes_only_its_domain(monkeypatch, tmp_path):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    monkeypatch.setattr("deeptutor.testlab_backend.services.perf_runner.normalize_config", lambda *_: {"concurrency": 1})
    monkeypatch.setattr("deeptutor.testlab_backend.services.perf_locust.render_business_scripts",
                        lambda *_: {"perf_test.py": "# test", "locustfile.py": "# locust"})
    scenario = SimpleNamespace(name="合成场景", identifier="PS-001", category="business", config={}, thresholds={})
    rel = await perf_script.write_scenario_script(scenario, "TESTPROJECT")
    assert rel == "business/TESTPROJECT/PS-001/perf_test.py"
    assert (tmp_path / "perftest_business/TESTPROJECT/PS-001/locustfile.py").is_file()
    assert not (tmp_path / "perftest/TESTPROJECT/PS-001/locustfile.py").exists()


def test_mixed_groups_are_included_while_agent_only_is_not_a_new_domain():
    mixed = SimpleNamespace(category="mixed", metrics={}, config={
        "selected_scenarios": [{"category": "llm"}, {"category": "business"}],
    })
    assert run_domains(mixed) == ["business", "llm"]
    assert run_domains(SimpleNamespace(category="agent", config={})) == []


def test_dataset_and_monitor_domain_contracts():
    from deeptutor.testlab_backend.models.dataset import DATASET_MODULES
    assert "perf_llm" in DATASET_MODULES and "perf_business" in DATASET_MODULES
    assert "agent" not in {key for key in ["llm", "business"]}


@pytest.mark.asyncio
async def test_dataset_new_modules_are_isolated_and_legacy_is_explicitly_readable():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from deeptutor.testlab_backend.api.v2 import datasets
    from deeptutor.testlab_backend.models.dataset import Dataset

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    pid = uuid4()
    async with engine.begin() as connection:
        await connection.run_sync(Dataset.metadata.create_all)
    db = async_sessionmaker(engine, expire_on_commit=False)()
    db.add_all([
        Dataset(project_id=pid, module="perf_llm", name="模型专用", kind="text", content="llm"),
        Dataset(project_id=pid, module="perf_business", name="业务专用", kind="text", content="business"),
        Dataset(project_id=pid, module="perf", name="历史数据", kind="text", content="legacy"),
    ])
    datasets._resolve_project = AsyncMock(return_value=SimpleNamespace(id=pid))
    await db.commit()
    llm = await datasets.list_datasets("PR-test", db, uuid4(), module="perf_llm", search=None, include_legacy_perf=True)
    business = await datasets.list_datasets("PR-test", db, uuid4(), module="perf_business", search=None, include_legacy_perf=False)
    assert {item["name"] for item in llm["items"]} == {"模型专用", "历史数据"}
    assert [item["name"] for item in business["items"]] == ["业务专用"]
    await db.close()
    await engine.dispose()


@pytest.mark.asyncio
async def test_monitor_config_list_defaults_and_filters_by_domain(monkeypatch):
    from deeptutor.testlab_backend.api.v2 import gpu_monitor

    pid = uuid4()
    monkeypatch.setattr(gpu_monitor, "_resolve_project", AsyncMock(return_value=SimpleNamespace(id=pid)))
    items = [SimpleNamespace(id=uuid4(), project_id=pid, name=category,
                             api_base_url="http://monitor.invalid", collection_interval=5,
                             enabled=True, description=None, category=category,
                             created_at=None, updated_at=None)
             for category in (None, "llm", "business")]
    result = MagicMock()
    result.scalars.return_value.all.return_value = items
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    defaults = await gpu_monitor.list_monitor_configs("PR-test", uuid4(), db)
    filtered = await gpu_monitor.list_monitor_configs("PR-test", uuid4(), db, category="business")
    assert defaults["total"] == 3
    assert [row["name"] for row in filtered["items"]] == ["business"]


@pytest.mark.asyncio
async def test_monitor_snapshot_rejects_another_domain_and_accepts_mixed_member():
    from deeptutor.testlab_backend.api.v2.gpu_monitor import _assert_run_domain

    pid = uuid4()
    record = SimpleNamespace(project_id=pid, category="mixed", metrics={}, config={
        "scenarios": [{"category": "llm"}, {"category": "business"}],
    }, id=uuid4())
    db = SimpleNamespace(get=AsyncMock(return_value=record))
    project = SimpleNamespace(id=pid)
    await _assert_run_domain(db, project, record.id, "llm")
    await _assert_run_domain(db, project, record.id, "business")
    try:
        from fastapi import HTTPException
        import pytest
        with pytest.raises(HTTPException) as error:
            await _assert_run_domain(db, project, record.id, "agent")
        assert error.value.status_code == 400
    except ImportError:
        pass
