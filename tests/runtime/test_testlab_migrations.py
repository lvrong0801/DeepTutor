from __future__ import annotations

import pytest

from deeptutor.runtime import testlab_migrations as migrations


class FakeInspector:
    def __init__(self, tables):
        self.tables = tables

    def get_table_names(self):
        return self.tables


def test_new_initialization_rejects_existing_business_schema(monkeypatch):
    monkeypatch.setattr(migrations, "inspect", lambda connection: FakeInspector(["users"]))
    marked = []
    monkeypatch.setattr(migrations.command, "stamp", lambda *args: marked.append(args))
    with pytest.raises(migrations.MigrationSafetyError, match="空业务库"):
        migrations.create_empty_baseline(object(), new_database=True)
    assert not marked


def test_empty_baseline_stamps_instead_of_replaying_history(monkeypatch):
    monkeypatch.setattr(migrations, "inspect", lambda connection: FakeInspector([]))
    monkeypatch.setattr(migrations, "load_business_models", lambda: None)
    created = []
    monkeypatch.setattr(migrations.Base.metadata, "create_all", lambda conn: created.append(conn))
    marks = []
    monkeypatch.setattr(migrations.command, "stamp", lambda *args: marks.append(args))
    connection = object()
    migrations.create_empty_baseline(connection, new_database=True)
    assert created == [connection]
    assert len(marks) == 1


def test_existing_database_requires_revision_history(monkeypatch):
    monkeypatch.setattr(migrations, "inspect", lambda connection: FakeInspector(["users"]))
    monkeypatch.setattr(migrations.MigrationContext, "configure", lambda connection, opts: type("Ctx", (), {"get_current_revision": lambda self: None})())
    with pytest.raises(migrations.MigrationSafetyError, match="版本记录"):
        migrations.create_empty_baseline(object(), new_database=False)


def test_specialized_agents_have_native_skills_chat_is_optional():
    from deeptutor.testlab_backend.services import skill_registry
    missing = [
        info["group"] for agent, info in skill_registry.AGENT_SKILL_TARGETS.items()
        if agent != "chat_agent" and not skill_registry.scan_group_skills(info["group"])
    ]
    assert missing == []
    assert skill_registry.scan_group_skills("chat") == []
    migrations.verify_runtime_assets()
