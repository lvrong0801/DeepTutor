"""知识库(RAG)可用性探测:开关能不能默认打开,取决于这里给出的原因是否准确。"""
import asyncio
import json
import types

import pytest

from deeptutor.testlab_backend.services import kb_status


def _write_config(tmp_path, entries: dict):
    path = tmp_path / "kb_config.json"
    path.write_text(json.dumps({"knowledge_bases": entries}, ensure_ascii=False), encoding="utf-8")
    return path


def _fake_probe_module(ok: bool, error: str | None = None):
    module = types.ModuleType("deeptutor.services.rag.pipelines.lightrag_server.probe")

    class Probe:
        def __init__(self):
            self.ok = ok
            self.base_url = "http://127.0.0.1:9621"
            self.core_version = "1.4.0"
            self.auth_required = True
            self.error = error

    async def probe_server(server_url, api_key=""):
        return Probe()

    module.probe_server = probe_server
    return module


def test_no_ready_kb_reports_actionable_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_status, "KB_CONFIG_PATH", _write_config(tmp_path, {
        "draft": {"status": "needs_reindex", "server_url": "http://127.0.0.1:9621"},
    }))
    result = asyncio.run(kb_status.check_knowledge_base_status())
    assert result["available"] is False
    assert "知识库" in result["reason"]


def test_missing_config_file_degrades_without_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_status, "KB_CONFIG_PATH", tmp_path / "absent.json")
    result = asyncio.run(kb_status.check_knowledge_base_status())
    assert result["available"] is False and result["reason"]


def test_reachable_kb_returns_connected_state(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_status, "KB_CONFIG_PATH", _write_config(tmp_path, {
        "local-lightrag": {
            "status": "ready", "type": "lightrag_server",
            "server_url": "http://127.0.0.1:9621", "api_key": "k",
        },
    }))
    monkeypatch.setitem(
        __import__("sys").modules,
        "deeptutor.services.rag.pipelines.lightrag_server.probe",
        _fake_probe_module(True),
    )
    result = asyncio.run(kb_status.check_knowledge_base_status())
    assert result["available"] is True
    assert result["kb_name"] == "local-lightrag"
    assert result["server_url"] == "http://127.0.0.1:9621"


def test_probe_failure_surfaces_underlying_error(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_status, "KB_CONFIG_PATH", _write_config(tmp_path, {
        "local-lightrag": {"status": "ready", "server_url": "http://127.0.0.1:9621"},
    }))
    monkeypatch.setitem(
        __import__("sys").modules,
        "deeptutor.services.rag.pipelines.lightrag_server.probe",
        _fake_probe_module(False, "ConnectError: connection refused"),
    )
    result = asyncio.run(kb_status.check_knowledge_base_status())
    assert result["available"] is False
    assert "connection refused" in result["reason"]


def test_kb_without_server_url_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_status, "KB_CONFIG_PATH", _write_config(tmp_path, {
        "broken": {"status": "ready"},
    }))
    result = asyncio.run(kb_status.check_knowledge_base_status())
    assert result["available"] is False
    assert "server_url" in result["reason"]
