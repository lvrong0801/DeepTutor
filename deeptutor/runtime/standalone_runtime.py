"""The one directory boundary needed by ordinary Next builds.

``npm run build`` owns and cleans ``.next-build``. The production Node server
runs from ``.next-web`` instead, so the build never deletes its files. An
explicit launcher action copies a completed build when it is actually about to
start the frontend; querying status and running the build do not copy anything.
Nothing here publishes release metadata or restarts a running server.
"""

import errno
import json
import os
from pathlib import Path
import shutil

DEFAULT_PRODUCTION_DIST_DIR = ".next-build"
DEFAULT_STANDALONE_RUNTIME_DIRNAME = ".next-web"
# Kept in parallel with launcher.SOURCE_BUILD_MARKER to avoid a runtime import
# cycle. A receipt is a cache hint, not an application or measurement record.
SOURCE_BUILD_RECEIPT_NAME = ".deeptutor-build.json"
PUBLISHED_RUNTIME_NAME = ".deeptutor-standalone.name"


def _fingerprint(value: str | None) -> str | None:
    if (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    ):
        return value
    return None


def _matching_runtime_receipt(
    web_root: Path,
    dist: Path,
    expected_fingerprint: str | None = None,
) -> bool:
    runtime = web_root / DEFAULT_STANDALONE_RUNTIME_DIRNAME
    build_id = runtime / "build-id.txt"
    running_id = runtime / dist.name / "BUILD_ID"
    marker = dist / SOURCE_BUILD_RECEIPT_NAME
    running_marker = runtime / SOURCE_BUILD_RECEIPT_NAME
    if not (runtime / "server.js").is_file() or not running_id.is_file():
        return False
    try:
        payload = json.loads(running_marker.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or _fingerprint(payload.get("fingerprint")) is None:
            return False
        if not running_id.read_bytes().strip() or not build_id.is_file():
            return False
        if running_id.read_bytes() != build_id.read_bytes():
            return False
        if marker.is_file() and marker.read_bytes() != running_marker.read_bytes():
            # The source build may be rotated after publication. If it still
            # exists with a new fingerprint, publish its new runtime instead
            # of pretending the two distinct artifacts are interchangeable.
            return False
        return (
            expected_fingerprint is None
            or payload == {"fingerprint": expected_fingerprint}
        )
    except (OSError, ValueError, TypeError):
        return False


def standalone_runtime(web_root: Path, dist_dir: str | None = None) -> Path:
    """Both launchers use the same simple build and runtime location."""

    dist_name = DEFAULT_PRODUCTION_DIST_DIR if dist_dir is None else dist_dir
    if not dist_name.strip() or Path(dist_name).name != dist_name or dist_name in {".", ".."}:
        raise ValueError("DEEPTUTOR_NEXT_DIST_DIR 必须是 web/ 下的单层目录名")
    if dist_name == DEFAULT_STANDALONE_RUNTIME_DIRNAME:
        raise ValueError(".next-web 仅供 standalone 运行，不能作为 Next 构建目录")
    return web_root / dist_name


def prepare_standalone_runtime(web_root: Path, *, dist_dir: str | None = None) -> Path:
    """Publish a completed build and its source-cache receipt together.

    Call this only when the launch path is about to start the frontend. A
    failed/missing build leaves an existing runtime untouched. A matching
    receipt and paired build ID let an interrupted launcher reuse that exact
    artifact with the source directory still present.
    """

    dist = standalone_runtime(web_root, dist_dir)
    if _matching_runtime_receipt(web_root, dist):
        return web_root / DEFAULT_STANDALONE_RUNTIME_DIRNAME
    source = dist / "standalone"
    if not (source / "server.js").is_file() or not (dist / "BUILD_ID").is_file():
        raise FileNotFoundError(
            errno.ENOENT,
            f"未找到 web/{dist.name}/standalone 构建产物；请先在 web/ 下执行 npm run build",
            str(source / "server.js"),
        )
    runtime = web_root / DEFAULT_STANDALONE_RUNTIME_DIRNAME
    marker = dist / SOURCE_BUILD_RECEIPT_NAME
    if not marker.is_file():
        raise FileNotFoundError(
            errno.ENOENT,
            f"未找到 web/{dist.name} 的构建指纹；请通过统一启动入口生成完整产物",
            str(marker),
        )
    # Never overwrite a live or partially published runtime. Fully populate a
    # sibling staging copy first, then switch only complete generated folders.
    # Renaming old folders, rather than recursively deleting them, avoids Windows
    # file locks and preserves a recoverable previous frontend on failure.
    suffix = str(os.getpid())
    counter = 0
    while True:
        candidate = suffix if counter == 0 else f"{suffix}-{counter}"
        retired = web_root / f"{DEFAULT_STANDALONE_RUNTIME_DIRNAME}-retired-{candidate}"
        replacement = web_root / f"{DEFAULT_STANDALONE_RUNTIME_DIRNAME}-staging-{candidate}"
        if not retired.exists() and not replacement.exists():
            break
        counter += 1
    archived = False
    try:
        shutil.copytree(source, replacement)
        (replacement / dist.name).mkdir(exist_ok=True)
        shutil.copy2(dist / "BUILD_ID", replacement / dist.name / "BUILD_ID")
        shutil.copy2(dist / "BUILD_ID", replacement / "build-id.txt")
        shutil.copy2(marker, replacement / SOURCE_BUILD_RECEIPT_NAME)
        # Complete metadata before switching directories: later bookkeeping
        # must not replace a good runtime with an incomplete published one.
        (replacement / PUBLISHED_RUNTIME_NAME).write_text(
            SOURCE_BUILD_RECEIPT_NAME + "\n", encoding="utf-8",
        )
        if runtime.exists():
            runtime.rename(retired)
            archived = True
        replacement.rename(runtime)
    except BaseException:
        if archived:
            if runtime.exists():
                # Do not discard evidence of a failed publication. The old
                # runtime remains restorable under the fixed public name.
                raise
            retired.rename(runtime)
        raise
    return runtime
