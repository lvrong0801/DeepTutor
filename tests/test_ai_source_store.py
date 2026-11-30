from pathlib import Path

import pytest

from deeptutor.services.storage.ai_source_store import AISourceStore


@pytest.mark.asyncio
async def test_sources_keep_original_parsed_text_and_metadata_per_module(tmp_path: Path):
    store = AISourceStore(tmp_path)
    parsed = {"filename": "需求.txt", "file_type": "txt", "text": "持久化条款", "chars": 5, "truncated": False}
    first = await store.put(module_id="web_agent", project_id="PR-1", owner_id="alice",
                            filename="需求.txt", raw="原始文本".encode(), parsed=parsed, content_type="text/plain")
    second = await store.put(module_id="api_agent", project_id="", owner_id="alice",
                             filename="需求.txt", raw="另一个模块".encode(), parsed=parsed, content_type="text/plain")
    assert first["attachment_id"] != second["attachment_id"]
    assert (tmp_path / "web_agent/PR-1").is_dir()
    assert (tmp_path / "api_agent/workspace").is_dir()
    loaded = await store.get(module_id="web_agent", attachment_id=first["attachment_id"], owner_id="alice")
    assert loaded["text"] == "持久化条款"
    assert Path(loaded["path"]).read_bytes() == "原始文本".encode()
    other = await store.get(module_id="api_agent", attachment_id=second["attachment_id"], owner_id="alice")
    assert Path(other["path"]).read_bytes() == "另一个模块".encode()
    with pytest.raises(FileNotFoundError):
        await store.get(module_id="web_agent", attachment_id=second["attachment_id"], owner_id="alice")
    with pytest.raises(FileNotFoundError):
        await store.get(module_id="web_agent", attachment_id=first["attachment_id"], owner_id="bob")


@pytest.mark.asyncio
async def test_paths_reject_traversal_and_unknown_ids(tmp_path: Path):
    store = AISourceStore(tmp_path)
    with pytest.raises(ValueError):
        await store.put(module_id="../shared", project_id="", owner_id="alice", filename="x.txt",
                        raw=b"x", parsed={"file_type": "txt", "text": "x", "chars": 1, "truncated": False},
                        content_type="text/plain")
    with pytest.raises(ValueError, match="附件标识"):
        await store.get(module_id="web_agent", attachment_id="../private", owner_id="alice")
