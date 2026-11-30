from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from deeptutor.testlab_backend.config import database
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillDeployment,
    SkillEvaluation,
    SkillRevision,
)
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions


@pytest_asyncio.fixture
async def upstream_store(monkeypatch, tmp_path: Path):
    groups = tmp_path / "groups"
    (groups / "infra").mkdir(parents=True)
    monkeypatch.setenv(revisions.DATA_ROOT_ENV, str(tmp_path / "evolution"))
    monkeypatch.setattr(revisions, "group_dir", lambda group: groups / group)
    url = f"sqlite+aiosqlite:///{(tmp_path / 'evolution.db').as_posix()}"
    monkeypatch.setattr(database, "engine", SimpleNamespace(url=make_url(url)))
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[SkillRevision.__table__, SkillDeployment.__table__, SkillEvaluation.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(revisions, "async_session_factory", factory)
    yield groups
    await engine.dispose()


@pytest.mark.asyncio
async def test_upstream_snapshot_is_a_review_candidate_not_a_live_overwrite(upstream_store):
    groups = upstream_store
    live = groups / "infra" / "learned"
    live.mkdir()
    local = "---\nname: learned\ndescription: Locally evolved\n---\nlocally evolved"
    upstream_text = "---\nname: learned\ndescription: Upstream improved\n---\nupstream improved"
    (live / "SKILL.md").write_text(local, encoding="utf-8")
    upstream = groups.parent / "upstream" / "learned"
    upstream.mkdir(parents=True)
    (upstream / "SKILL.md").write_text(upstream_text, encoding="utf-8")

    revision_id = revisions.stage_upstream_revision_blocking(
        "infra_agent", "learned", upstream,
    )
    details = await revisions.revision_details(revision_id)
    assert details["status"] == "draft"
    assert details["operation"] == "update"
    assert details["content"] == (upstream / "SKILL.md").read_bytes().decode("utf-8")
    assert (live / "SKILL.md").read_text(encoding="utf-8") == local
    assert revisions.stage_upstream_revision_blocking("infra_agent", "learned", upstream) == revision_id
