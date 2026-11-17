from pathlib import Path
import shutil

import pytest

from deeptutor.runtime.standalone_runtime import (
    prepare_standalone_runtime,
    standalone_runtime,
)


def _build(web: Path) -> Path:
    dist = web / ".next-build"
    standalone = dist / "standalone"
    static = standalone / ".next-build" / "static" / "chunks"
    static.mkdir(parents=True)
    (static / "app.js").write_text("v1", encoding="utf-8")
    (standalone / "server.js").write_text("v1", encoding="utf-8")
    (dist / "BUILD_ID").write_text("build-1", encoding="utf-8")
    return dist


def test_rebuild_cannot_delete_the_running_standalone(tmp_path: Path) -> None:
    web = tmp_path / "web"
    dist = _build(web)

    runtime = prepare_standalone_runtime(web)
    assert runtime == web / ".next-web"
    shutil.rmtree(dist)

    assert (runtime / "server.js").read_text(encoding="utf-8") == "v1"
    assert (runtime / ".next-build" / "static" / "chunks" / "app.js").is_file()


def test_failed_staging_copy_does_not_touch_the_current_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = tmp_path / "web"
    dist = _build(web)
    runtime = prepare_standalone_runtime(web)
    (dist / "standalone" / "server.js").write_text("v2", encoding="utf-8")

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
    dist = _build(web)
    runtime = prepare_standalone_runtime(web)
    (dist / "standalone" / "server.js").write_text("v2", encoding="utf-8")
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
    dist = _build(web)
    runtime = prepare_standalone_runtime(web)
    (runtime / "old-version.js").write_text("only-v1", encoding="utf-8")
    (dist / "standalone" / "server.js").write_text("v2", encoding="utf-8")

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
