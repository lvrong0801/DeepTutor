from pathlib import Path
import json
import shutil
import subprocess

import pytest

from deeptutor.runtime import launcher
from deeptutor.runtime.standalone_runtime import (
    SOURCE_BUILD_RECEIPT_NAME,
    _matching_runtime_receipt,
    prepare_standalone_runtime,
    standalone_runtime,
)


def write_build_receipt(dist: Path, fingerprint: str = "a" * 64) -> None:
    (dist / SOURCE_BUILD_RECEIPT_NAME).write_text(
        json.dumps({"fingerprint": fingerprint}),
        encoding="utf-8",
    )


def _build(
    web: Path,
    fingerprint: str = "a" * 64,
    build_id: str = "build-1",
    version: str = "v1",
) -> Path:
    dist = web / ".next-build"
    standalone = dist / "standalone"
    static = standalone / ".next-build" / "static" / "chunks"
    static.mkdir(parents=True)
    (static / "app.js").write_text(version, encoding="utf-8")
    (standalone / "server.js").write_text(version, encoding="utf-8")
    (dist / "BUILD_ID").write_text(build_id, encoding="utf-8")
    write_build_receipt(dist, fingerprint)
    return dist


def _replace_build(web: Path, build_id: str = "build-2") -> Path:
    dist = web / ".next-build"
    shutil.rmtree(dist)
    return _build(web, "b" * 64, build_id, "v2")


def test_rebuild_cannot_delete_the_running_standalone(tmp_path: Path) -> None:
    web = tmp_path / "web"
    dist = _build(web)

    runtime = prepare_standalone_runtime(web)
    assert runtime == web / ".next-web"
    shutil.rmtree(dist)

    assert (runtime / "server.js").read_text(encoding="utf-8") == "v1"
    assert (runtime / ".next-build" / "static" / "chunks" / "app.js").is_file()


@pytest.fixture
def project_launcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Use a stable application version outside the temporary web fixture."""
    from deeptutor.runtime import launcher as module

    monkeypatch.setattr(module, "PACKAGE_ROOT", tmp_path / "package")
    return module


def _fake_source_build(web: Path, build_id: str):
    dist = web / ".next-build"
    shutil.rmtree(dist, ignore_errors=True)
    # Do not create the receipt here: the real launcher computes it before
    # the tool rotates the old dist, then writes it after this function returns.
    _build(web, build_id=build_id, version=build_id)
    (dist / SOURCE_BUILD_RECEIPT_NAME).unlink()
    return subprocess.CompletedProcess(["npm", "run", "build"], 0)


def test_same_source_reuses_published_runtime_after_build_is_rotated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.runtime import launcher

    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text('{"scripts":{"build":"next build"}}', encoding="utf-8")
    monkeypatch.setattr(
        project_launcher.subprocess, "run", lambda *_args, **_kwargs: _fake_source_build(web, "build-1"),
    )
    launcher._ensure_source_production_build(
        web, "npm", api_base="http://localhost:8001", auth_enabled=False,
    )
    runtime = prepare_standalone_runtime(web)
    fingerprint = json.loads(
        (runtime / SOURCE_BUILD_RECEIPT_NAME).read_text(encoding="utf-8")
    )["fingerprint"]
    env = launcher._source_production_env(
        api_base="http://localhost:8001", auth_enabled=False,
    )
    assert _matching_runtime_receipt(web, web / ".next-build", fingerprint)
    assert not _matching_runtime_receipt(web, web / ".next-build", "b" * 64)
    shutil.rmtree(web / ".next-build")
    monkeypatch.setattr(
        project_launcher.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("unchanged sources must not rebuild"),
    )

    launcher._ensure_source_production_build(
        web, "npm", api_base="http://localhost:8001", auth_enabled=False,
    )
    assert prepare_standalone_runtime(web) == runtime
    assert (runtime / "build-id.txt").read_bytes() == (runtime / ".next-build" / "BUILD_ID").read_bytes()
    assert json.loads((runtime / SOURCE_BUILD_RECEIPT_NAME).read_text(encoding="utf-8"))["fingerprint"] == fingerprint


def test_source_change_never_reuses_a_stale_published_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.runtime import launcher

    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text('{"scripts":{"build":"next build"}}', encoding="utf-8")
    monkeypatch.setattr(
        project_launcher.subprocess, "run", lambda *_args, **_kwargs: _fake_source_build(web, "build-1"),
    )
    launcher._ensure_source_production_build(
        web, "npm", api_base="http://localhost:8001", auth_enabled=False,
    )
    prepare_standalone_runtime(web)
    shutil.rmtree(web / ".next-build")

    (web / "application.js").write_text("source changed", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        project_launcher.subprocess,
        "run",
        lambda *_args, **_kwargs: calls.append("build") or _fake_source_build(web, "build-2"),
    )
    launcher._ensure_source_production_build(
        web, "npm", api_base="http://localhost:8001", auth_enabled=False,
    )
    runtime = prepare_standalone_runtime(web)

    assert calls == ["build"]
    assert (runtime / "server.js").read_text(encoding="utf-8") == "build-2"
    assert (runtime / "build-id.txt").read_text(encoding="utf-8") == "build-2"


def test_failed_staging_copy_does_not_touch_the_current_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = tmp_path / "web"
    _build(web)
    runtime = prepare_standalone_runtime(web)
    _replace_build(web)

    original_copytree = shutil.copytree

    def refuse_staging_copy(source, destination, *args, **kwargs):
        if ".next-web-staging-" in str(destination):
            target = Path(destination)
            target.mkdir()
            (target / "server.js").write_text("partial-v2", encoding="utf-8")
            raise PermissionError(13, "Permission denied", str(target))
        return original_copytree(source, destination, *args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", refuse_staging_copy)
    with pytest.raises(PermissionError):
        prepare_standalone_runtime(web)
    assert (runtime / "server.js").read_text(encoding="utf-8") == "v1"
    assert not list(web.glob(".next-web-retired-*"))


def test_failed_publication_restores_the_previous_complete_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = tmp_path / "web"
    _build(web)
    runtime = prepare_standalone_runtime(web)
    _replace_build(web)
    original_rename = Path.rename

    def refuse_new_runtime(path: Path, target: Path):
        if path.name.startswith(".next-web-staging-"):
            raise PermissionError(13, "Permission denied", str(target))
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", refuse_new_runtime)
    with pytest.raises(PermissionError):
        prepare_standalone_runtime(web)
    assert (runtime / "server.js").read_text(encoding="utf-8") == "v1"
    assert not list(web.glob(".next-web-retired-*"))


def test_second_publication_keeps_previous_runtime_recoverable(tmp_path: Path) -> None:
    web = tmp_path / "web"
    _build(web)
    runtime = prepare_standalone_runtime(web)
    (runtime / "old-version.js").write_text("only-v1", encoding="utf-8")
    _replace_build(web)

    assert prepare_standalone_runtime(web) == runtime
    assert (runtime / "server.js").read_text(encoding="utf-8") == "v2"
    # Fresh staging avoids mixing the old build's removed chunks into v2.
    assert not (runtime / "old-version.js").exists()
    retired = list(web.glob(".next-web-retired-*"))
    assert len(retired) == 1
    assert (retired[0] / "server.js").read_text(encoding="utf-8") == "v1"
    assert (retired[0] / "old-version.js").is_file()
    assert not list(web.glob(".next-web-staging-*"))


def test_incomplete_build_does_not_create_runtime(tmp_path: Path) -> None:
    web = tmp_path / "web"
    with pytest.raises(FileNotFoundError, match="npm run build"):
        prepare_standalone_runtime(web)
    assert not (web / ".next-web").exists()


def test_runtime_cannot_be_a_build_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="不能作为 Next 构建目录"):
        standalone_runtime(tmp_path, ".next-web")


def test_packaged_build_keeps_the_legacy_next_directory(monkeypatch, tmp_path: Path) -> None:
    from scripts import prepare_web_package as package

    calls = []
    package_dir = tmp_path / "package"

    def fake_build(command, **kwargs):
        calls.append((command, kwargs))
        standalone = Path(kwargs["cwd"]) / ".next" / "standalone"
        standalone.mkdir(parents=True)
        (standalone / "server.js").write_text("server", encoding="utf-8")

    monkeypatch.setattr(package.subprocess, "run", fake_build)
    monkeypatch.setattr(package, "WEB_DIR", tmp_path / "web")
    monkeypatch.setattr(package, "PACKAGE_DIR", package_dir)

    package.prepare_web_package()

    [(_command, options)] = calls
    assert options["env"]["DEEPTUTOR_NEXT_DIST_DIR"] == ".next"
    assert options["cwd"] == tmp_path / "web"
    assert options["check"] is True
    assert (package_dir / "server.js").is_file()
