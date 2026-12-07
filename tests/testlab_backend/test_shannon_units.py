"""Offline contracts: no live target, model, Docker, Temporal or production DB."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from unittest.mock import patch

import pytest
import yaml

from deeptutor.engines.shannon.source_import import SourceImportError, import_source, verify_imported_source
from deeptutor.engines.shannon.runner import SidecarUnavailable, command_prefix, minimal_environment, run_tool
from deeptutor.multi_user import paths
from deeptutor.testlab_backend.services import shannon_secrets
from deeptutor.testlab_backend.services.shannon_contract import (
    AuthConfig, CreateShannonRequest, ProviderMetadata, ShannonCredentialRequest, ShannonError,
    ShannonInput, ShannonModelRequest, authentication_payload, command_arguments, configuration_document,
    model_document, validate_blind_patterns, validate_target_url,
)
from deeptutor.testlab_backend.services.shannon_results import EvidenceError, parse_sarif, safe_relative


def auth() -> AuthConfig:
    return AuthConfig(username="$password-user@example.test", login_url="http://localhost/",
                      login_flow=["Type $username", "Type $password", "Type $totp", "Click Sign in"],
                      success_path="/dashboard", explicit=True)


def sarif(uri: str = "app.py") -> dict:
    return {"version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "Shannon", "rules": [{"id": "shannon/injection",
            "fullDescription": {"text": "Unsanitized database input"}, "properties": {"severity": "High"}}]}},
        "results": [{"ruleId": "shannon/injection", "level": "error", "message": {"text": "SQL injection proven"},
                     "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
                                                           "region": {"startLine": 7}}}],
                     "properties": {"endpoint": "http://localhost/?q=1", "severity": "Critical"}}],
    }]}


@pytest.mark.parametrize("value", ["http://localhost/", "http://localhost:80/app"])
def test_local_http_policy(value):
    assert validate_target_url(value) == value


@pytest.mark.parametrize("value", ["http://localhost:5000/", "http://127.0.0.1/", "https://localhost/",
                                  "http://localhost@evil.test/", "http://localhost:80/?a=1", "http://example.test/"])
def test_target_policy_is_not_dns_probe(value):
    with pytest.raises((ValueError, ShannonError)):
        validate_target_url(value)


def test_native_form_substitution_preserves_literals_and_requires_totp():
    payload = authentication_payload(auth(), password="actual-password", totp="actual-totp")
    assert payload["login_flow"] == ["Type $password-user@example.test",
                                      "Type actual-password", "Type actual-totp", "Click Sign in"]
    assert payload["credentials"]["password"] == "actual-password"
    with pytest.raises(ShannonError, match="totp"):
        authentication_payload(auth(), password="actual-password", totp=None)
    document = configuration_document(target_url="http://localhost/", authentication=payload)
    assert yaml.safe_load(document)["exploit"] == "true"
    assert "yourpassword" not in document


def test_model_document_contains_no_actual_key():
    request = ShannonModelRequest(provider=ProviderMetadata(provider_id="custom-gateway",
        base_url="http://model.example/v1", model_id="model-id", context_window=8192, max_tokens=256), api_key="secret")
    document = json.loads(model_document(request.provider))
    provider = document["providers"]["custom-gateway"]
    assert provider["api"] == "openai-completions"
    assert "secret" not in json.dumps(document)


def test_target_credentials_validation():
    with pytest.raises(ValueError):
        ShannonCredentialRequest(credential_id="a" * 32)
    with pytest.raises(ValueError):
        ShannonCredentialRequest(fields={"$ai_api_key": "wrong"})
    with pytest.raises(ValueError):
        validate_blind_patterns(["bad"])
    assert validate_blind_patterns(["192.168.1.*"]) == ["192.168.1.*"]


def test_cli_arguments_are_an_array_and_command_rejects_shell(tmp_path):
    args = command_arguments("http://localhost/", tmp_path / "repo", "a" * 32,
                             tmp_path / "private" / "config.yaml", tmp_path / "private" / "models.json")
    assert args[0] == "start" and "-w" in args and "--follow" in args
    assert ";" not in " ".join(args)


def test_secret_generations_pinned_and_owner_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path)
    owner = str(uuid4())
    identity, generation = uuid4().hex, uuid4().hex
    created = shannon_secrets.put(owner, identity, generation, {"password": "one", "totp": "second"}, kind="form")
    same = shannon_secrets.select_generation(owner, identity, generation, created["fingerprint_sha256"])
    assert same["fingerprint_sha256"] == created["fingerprint_sha256"]
    with pytest.raises(shannon_secrets.CredentialError):
        shannon_secrets.read(str(uuid4()), identity, generation, "password")
    with pytest.raises(shannon_secrets.CredentialError):
        shannon_secrets.read(owner, identity, generation, "api_key")
    with pytest.raises(shannon_secrets.CredentialError):
        shannon_secrets.put(owner, identity, generation, {"password": "replacement"}, kind="form")
    stored = json.loads((tmp_path / "user-secrets" / owner / "shannon" / f"{identity}.json").read_text())
    assert stored["generations"][generation]["values"]["password"] == "one"


def test_minimal_environment_never_copies_database_or_inherited_key(monkeypatch):
    monkeypatch.setenv("TESTLAB_DB_URL", "postgresql://secret")
    monkeypatch.setenv("TESTLAB_SHANNON_AI_API_KEY", "inherited-model-secret")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy")
    value = minimal_environment(api_key="chosen", model="custom:model")
    assert value["SHANNON_AI_API_KEY"] == "chosen"
    assert not set(value) & {"TESTLAB_DB_URL", "HTTP_PROXY", "TESTLAB_SHANNON_AI_API_KEY"}
    monkeypatch.setenv("TESTLAB_SHANNON_CLI_COMMAND", '["bash", "cli"]')
    with pytest.raises(SidecarUnavailable):
        command_prefix()


@pytest.mark.asyncio
async def test_subprocess_redaction_accepts_public_status_environment(tmp_path):
    script = tmp_path / "offline_cli.py"
    script.write_text("import sys\nprint('status fixture')\nprint('diagnostic fixture', file=sys.stderr)\n",
                      encoding="utf-8")
    result = await run_tool([sys.executable, str(script)], tmp_path,
                            env={"PATH": os.environ.get("PATH", "")}, timeout_seconds=20)
    assert result["exit_code"] == 0
    assert "status fixture" in result["stdout"]
    assert (tmp_path / ".cli.stderr").is_file()


@pytest.mark.asyncio
async def test_subprocess_redacts_only_configured_secret(tmp_path):
    script = tmp_path / "offline_secret.py"
    script.write_text("print('api_key=fixture-key')\n", encoding="utf-8")
    result = await run_tool([sys.executable, str(script)], tmp_path,
                            env={"SHANNON_AI_API_KEY": "fixture-key"}, timeout_seconds=20)
    assert "fixture-key" not in result["stdout"]
    assert "***REDACTED***" in result["stdout"]


def git(root: Path, *args: str):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env={
        **os.environ, "GIT_AUTHOR_NAME": "offline", "GIT_AUTHOR_EMAIL": "offline@localhost",
        "GIT_COMMITTER_NAME": "offline", "GIT_COMMITTER_EMAIL": "offline@localhost",
    })


def test_git_snapshot_is_bound_to_commit_and_detects_changes(tmp_path):
    repository, snapshots = tmp_path / "repo", tmp_path / "snapshots"
    repository.mkdir()
    (repository / "app.py").write_bytes(b"\xef\xbb\xbfvalue = 1\r\n")
    git(repository, "init")
    git(repository, "add", "app.py")
    git(repository, "commit", "-m", "fixture")
    first = import_source(repository, snapshots)
    assert (Path(first["path"]) / "app.py").read_bytes() == b"value = 1\n"
    assert (Path(first["path"]) / "untracked.txt").exists() is False
    (repository / "app.py").write_text("unsafe-uncommitted = True")
    second = import_source(repository, snapshots)
    assert second["tree_sha256"] == first["tree_sha256"]
    verify_imported_source(Path(first["path"]), first)
    os.chmod(Path(first["path"]) / "app.py", 0o600)
    (Path(first["path"]) / "app.py").write_text("tampered")
    with pytest.raises(SourceImportError, match="hash"):
        verify_imported_source(Path(first["path"]), first)
    fail_repo = tmp_path / "fail"
    fail_repo.mkdir()
    with pytest.raises(SourceImportError):
        import_source(fail_repo, snapshots)


def test_source_snapshot_failure_does_not_remove_existing_target(tmp_path, monkeypatch):
    destination = tmp_path / "snapshots" / ("a" * 64)
    destination.mkdir(parents=True)
    marker = destination / "operator-owned"
    marker.write_text("keep")
    import deeptutor.engines.shannon.source_import as source_import
    monkeypatch.setattr(source_import, "_digest", lambda records: "a" * 64)
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / "app.py").write_text("value = 1\r\n", encoding="utf-8")
    git(repository, "init")
    git(repository, "add", "app.py")
    git(repository, "commit", "-m", "fixture")
    with pytest.raises(SourceImportError, match="manifest"):
        import_source(repository, tmp_path / "snapshots")
    snapshot = {"path": str(destination), "commit": "a" * 40,
                "tree_sha256": "a" * 64, "files": 1, "bytes": 9}
    with pytest.raises(SourceImportError, match="manifest"):
        verify_imported_source(destination, snapshot)
    monkeypatch.setattr(source_import, "_digest", lambda records: "b" * 64)
    collision = tmp_path / "snapshots" / ("b" * 64)
    # Fail during creation, not by pre-creating the content-addressed target.
    # Only this incomplete directory may be removed by the importer.
    original_open = os.open
    def fail_snapshot_content(path, flags, mode=0o777, **kwargs):
        if Path(path).name == "app.py":
            raise OSError("offline injected write failure")
        return original_open(path, flags, mode, **kwargs)
    with pytest.raises(SourceImportError, match="快照写入失败"):
        with patch.object(source_import.os, "open", fail_snapshot_content):
            import_source(repository, tmp_path / "snapshots")
    assert marker.read_text() == "keep"
    assert not collision.exists()


def test_source_location_must_exist_in_locked_snapshot(tmp_path):
    from deeptutor.testlab_backend.services.shannon_results import verify_source_location
    app = tmp_path / "app.py"
    app.write_bytes(b"first\nsecond\n")
    verify_source_location(tmp_path, {"code_file": "app.py", "line": "2"})
    with pytest.raises(EvidenceError, match="行号"):
        verify_source_location(tmp_path, {"code_file": "app.py", "line": "99"})
    with pytest.raises(EvidenceError, match="源码定位"):
        verify_source_location(tmp_path, {"code_file": "outside.py", "line": "1"})


def test_sarif_finding_is_a_projection_not_independent_replay():
    findings = parse_sarif(sarif())
    assert len(findings) == 1
    finding = findings[0]
    assert finding["severity"] == "Critical"
    assert finding["review"]["independent_poc_replay"] == "not_performed"
    assert finding["code_file"] == "app.py"


def test_sarif_cannot_promote_blocked_or_unknown_findings():
    with pytest.raises(EvidenceError):
        parse_sarif({**sarif(), "runs": [{**sarif()["runs"][0], "results": [{
            "ruleId": "shannon/injection", "level": "note", "message": {"text": "blocked SSRF"},
            "properties": {"status": "blocked"}, "locations": [],
        }]}]})
    with pytest.raises(EvidenceError):
        parse_sarif(sarif("../outside.py"))
    duplicate = sarif()
    duplicate["runs"][0]["results"].append(duplicate["runs"][0]["results"][0].copy())
    with pytest.raises(EvidenceError):
        parse_sarif(duplicate)
