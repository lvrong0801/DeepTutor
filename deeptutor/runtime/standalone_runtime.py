"""The one directory boundary needed by ordinary Next builds.

``npm run build`` owns and cleans ``.next-build``. The production Node server
runs from ``.next-web`` instead, so the build never deletes its files. An
explicit launcher action copies a completed build when it is actually about to
start the frontend; querying status and running the build do not copy anything.
Nothing here publishes release metadata or restarts a running server.
"""

import errno
import os
from pathlib import Path
import shutil

DEFAULT_PRODUCTION_DIST_DIR = ".next-build"
DEFAULT_STANDALONE_RUNTIME_DIRNAME = ".next-web"


def standalone_runtime(web_root: Path, dist_dir: str | None = None) -> Path:
    """Both launchers use the same simple build and runtime location."""

    dist_name = DEFAULT_PRODUCTION_DIST_DIR if dist_dir is None else dist_dir
    if not dist_name.strip() or Path(dist_name).name != dist_name or dist_name in {".", ".."}:
        raise ValueError("DEEPTUTOR_NEXT_DIST_DIR 必须是 web/ 下的单层目录名")
    if dist_name == DEFAULT_STANDALONE_RUNTIME_DIRNAME:
        raise ValueError(".next-web 仅供 standalone 运行，不能作为 Next 构建目录")
    return web_root / dist_name


def prepare_standalone_runtime(web_root: Path, *, dist_dir: str | None = None) -> Path:
    """Copy a completed standalone build into the stable runtime directory.

    Call this only when the launch path is about to start the frontend. A
    failed/missing build leaves an existing runtime untouched.
    """

    dist = standalone_runtime(web_root, dist_dir)
    source = dist / "standalone"
    if not (source / "server.js").is_file() or not (dist / "BUILD_ID").is_file():
        raise FileNotFoundError(
            errno.ENOENT,
            f"未找到 web/{dist.name}/standalone 构建产物；请先在 web/ 下执行 npm run build",
            str(source / "server.js"),
        )
    runtime = web_root / DEFAULT_STANDALONE_RUNTIME_DIRNAME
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
