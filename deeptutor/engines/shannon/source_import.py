"""Read-only, content-addressed Git snapshots; no upstream files are vendored."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tarfile

from deeptutor.testlab_backend.services.shannon_contract import ShannonError


class SourceImportError(ShannonError):
    pass


def _git(args: list[str], *, cwd: Path | None = None) -> bytes:
    environment = {name: os.environ.get(name, "") for name in (
        "PATH", "HOME", "SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        "TMP", "TEMP", "GIT_EXEC_PATH",
    ) if os.environ.get(name)}
    environment.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"})
    try:
        result = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None,
                                env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                                check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceImportError("本地 Git 来源不可读取或执行超时") from exc
    if result.returncode:
        raise SourceImportError("本地 Git 工作树、引用或归档读取失败")
    return result.stdout


def _top_level(source: Path) -> Path:
    try:
        top = Path(_git(["rev-parse", "--show-toplevel"], cwd=source).decode().strip()).resolve(strict=True)
        git = Path(_git(["rev-parse", "--absolute-git-dir"], cwd=source).decode().strip()).resolve(strict=True)
        actual = source.resolve(strict=True)
    except (OSError, UnicodeError) as exc:
        raise SourceImportError("源码根目录或 Git 元数据无法解析") from exc
    if actual != top or not top.is_dir() or not git.is_dir():
        raise SourceImportError("必须提供 Git 根目录；禁止子目录或隐式 clone")
    return top


def _relative(value: str) -> PurePosixPath:
    if "\x00" in value or "\\" in value:
        raise SourceImportError("Git 文件路径格式被拒绝")
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or ".git" in path.parts:
        raise SourceImportError("源码路径越界或包含嵌入 .git")
    return path


def _safe_destination(root: Path, relative: PurePosixPath) -> Path:
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.exists() and (current.is_symlink() or not current.is_dir()):
            raise SourceImportError("快照目录已被替换或链接")
        current.mkdir(mode=0o700, exist_ok=True)
    path = current / relative.name
    if path.is_symlink() or path.exists():
        raise SourceImportError("快照文件重复或目标已存在")
    return path


def _digest(records: list[tuple[PurePosixPath, bytes, int]]) -> str:
    digest = hashlib.sha256()
    for relative, data, _ in records:
        encoded = str(relative).encode()
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def import_source(source: Path, staging_root: Path, *, git_ref: str | None = None,
                  expected_tree_hash: str | None = None, max_file_bytes: int = 512 * 1024,
                  max_files: int = 10_000, max_total_bytes: int = 100 * 1024 * 1024) -> dict:
    """Export exactly one commit; reject links, paths, large files and collisions."""
    root = _top_level(source)
    requested = git_ref or "HEAD"
    commit = _git(["rev-parse", "--verify", "--end-of-options", f"{requested}^{{commit}}"], cwd=root).decode().strip()
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
        raise SourceImportError("commit ID 不是完整对象 ID")
    archive_bytes = _git(["archive", "--format=tar", commit], cwd=root)
    if len(archive_bytes) > max_total_bytes * 12 + 1024 * 1024:
        raise SourceImportError("Git archive 超出离线读取预算")
    records: list[tuple[PurePosixPath, bytes, int]] = []
    seen_directories: set[str] = set()
    seen_files: set[str] = set()
    size = 0
    counts = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            for member in archive:
                relative = _relative(member.name)
                text = str(relative).rstrip("/")
                if member.isdir():
                    seen_directories.add(text)
                    continue
                if text in seen_files:
                    raise SourceImportError("快照包含重复路径")
                # There is no useful dynamic test when files live inside a file.
                if any(parent in seen_files for parent in PurePosixPath(text).parents if str(parent) != "."):
                    raise SourceImportError("快照同时包含文件及其同名父目录")
                if text in seen_directories or any(
                    str(path).startswith(text + "/") for path in seen_files
                ):
                    raise SourceImportError("Git 文件/目录路径冲突")
                if not member.isfile() or member.issym() or member.islnk():
                    raise SourceImportError("只允许普通文件；拒绝符号/硬链接、设备与 FIFO")
                counts += 1
                if counts > max_files:
                    raise SourceImportError("源码普通文件数超过 10000")
                handle = archive.extractfile(member)
                data = handle.read(max_file_bytes + 1) if handle else b""
                if len(data) > max_file_bytes or len(data) != member.size:
                    raise SourceImportError("源码文件过大或 tar 内容不完整")
                if data.startswith(b"\xef\xbb\xbf"):
                    data = data[3:]
                data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                size += len(data)
                if len(data) > max_file_bytes or size > max_total_bytes:
                    raise SourceImportError("规范化源码超过文件/总量预算")
                seen_files.add(text)
                records.append((PurePosixPath(text), data, 0o555 if member.mode & 0o100 else 0o444))
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise SourceImportError("Git archive 不是可验证的普通文件 tar 包") from exc
    digest = _digest(records)
    if expected_tree_hash and digest != expected_tree_hash:
        raise SourceImportError("源码快照内容 hash 不匹配")
    root = staging_root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = root / digest
    result = {"path": str(destination), "commit": commit, "tree_sha256": digest,
              "files": len(records), "bytes": size}
    if destination.exists():
        verify_imported_source(destination, result)
        return result
    created = False
    try:
        destination.mkdir(mode=0o700)
        created = True
        for relative, data, mode in records:
            path = _safe_destination(destination, relative)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(path, mode)
        manifest = {"schema": "shannon-source/v1", "commit": commit, "source_files": len(records),
                    "bytes": size, "tree_sha256": digest, "imported_at": datetime.now(timezone.utc).isoformat(),
                    "line_endings": "LF", "strip_utf8_bom": True,
                    "files": [{"path": str(relative), "sha256": hashlib.sha256(data).hexdigest()}
                              for relative, data, _ in records]}
        manifest_path = destination / ".import-manifest.json"
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(manifest, handle, ensure_ascii=True, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(manifest_path, 0o444)
    except Exception as exc:
        if created:
            _discard_incomplete_import(destination)
        if isinstance(exc, ShannonError):
            raise
        raise SourceImportError("快照写入失败；仅清理本次创建的未完成目录") from exc
    return result


def _discard_incomplete_import(destination: Path) -> None:
    """Remove no sibling, source Git repository, operator file, or pre-existing snapshot."""
    import shutil
    import sys
    if sys.platform != "win32":
        shutil.rmtree(destination)
        return
    for root, _, files in os.walk(destination):
        for filename in files:
            os.chmod(Path(root) / filename, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(destination)


def verify_imported_source(destination: Path, expected: dict) -> None:
    """Recompute the full controlled file set before each prepare/run/reconcile."""
    marker = destination / ".import-manifest.json"
    if destination.is_symlink() or not destination.is_dir():
        raise SourceImportError("源码快照类型被拒绝")
    if Path(expected.get("path", "")).resolve() != destination.resolve():
        raise SourceImportError("快照路径被替换或与登记位置不同")
    if marker.is_symlink():
        raise SourceImportError("快照 manifest 类型/大小无效")
    try:
        if marker.stat().st_size > 32 * 1024 * 1024:
            raise SourceImportError("快照 manifest 类型/大小无效")
        manifest = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceImportError("快照 manifest 不可读") from exc
    if (not isinstance(manifest, dict) or manifest.get("schema") != "shannon-source/v1"
            or manifest.get("commit") != expected.get("commit")
            or manifest.get("tree_sha256") != expected.get("tree_sha256")
            or manifest.get("source_files") != expected.get("files")
            or manifest.get("bytes") != expected.get("bytes")):
        raise SourceImportError("快照 manifest 与任务绑定不一致")
    records: list[tuple[PurePosixPath, bytes, int]] = []
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) > 10000:
        raise SourceImportError("快照文件清单损坏")
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise SourceImportError("快照文件项损坏")
        relative = _relative(entry["path"])
        if str(relative) in seen:
            raise SourceImportError("快照文件清单包含重复路径")
        seen.add(str(relative))
        path = destination.joinpath(*relative.parts)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
            raise SourceImportError("快照文件已越界或被链接替换")
        content = path.read_bytes()
        if entry.get("sha256") != hashlib.sha256(content).hexdigest():
            raise SourceImportError("快照文件 hash 已改变")
        records.append((relative, content, 0))
    if (_digest(records) != expected["tree_sha256"] or len(records) != expected["files"]
            or sum(len(content) for _, content, _ in records) != expected["bytes"]):
        raise SourceImportError("快照整体内容 hash 已改变")
    extra = [entry for entry in destination.rglob("*") if entry.is_file() and entry != marker
             and str(Path(entry.relative_to(destination).as_posix())) not in seen]
    if extra:
        raise SourceImportError("快照出现未登记文件，拒绝复用")
