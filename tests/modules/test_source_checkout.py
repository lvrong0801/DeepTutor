from pathlib import Path

from deeptutor.modules import catalog


def test_source_distribution_retains_existing_build_support():
    assert catalog.source_checkout() is True
    assert catalog.module_enabled("server") is True
    assert catalog.module_enabled("calendar") is True
    assert catalog.module_enabled("notebook") is True


def test_source_detection_accepts_either_source_build_helper(tmp_path: Path):
    (tmp_path / "pyproject.toml").touch()
    assert catalog._is_source_checkout(tmp_path) is False
    (tmp_path / "build_support.py").touch()
    assert catalog._is_source_checkout(tmp_path) is True
    (tmp_path / "build_support.py").unlink()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "build_modules.py").touch()
    assert catalog._is_source_checkout(tmp_path) is True


def test_wheel_root_and_missing_project_remain_core_only(tmp_path: Path):
    assert catalog._is_source_checkout(tmp_path) is False
    (tmp_path / "build_support.py").touch()
    assert catalog._is_source_checkout(tmp_path) is False
    (tmp_path / "pyproject.toml").touch()
    assert catalog._is_source_checkout(tmp_path) is True
