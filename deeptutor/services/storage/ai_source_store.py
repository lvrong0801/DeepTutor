"""Assistant-scoped original attachments and their extracted content.

Each source is committed as one directory before its id is returned. The
conversation can keep the small id while the original and parsed text survive
outside a model context window. This is storage, not an implicit memory/index.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

_MODULE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_ATTACHMENT = re.compile(r"^[a-f0-9]{32}$")


def _part(value: str, label: str) -> str:
    value = value.strip()
    if not _MODULE.fullmatch(value):
        raise ValueError(f"非法{label}")
    return value


def _owner(value: str) -> str:
    return hashlib.sha256((value or "local-admin").encode("utf-8")).hexdigest()[:16]


def _filename(value: str) -> str:
    # Browser multipart filenames can contain either kind of separator.
    safe = Path(value.replace("\\", "/")).name
    safe = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", safe).strip(" .")
    safe = safe[:180] or "source"
    return "source-" + safe if safe.lower() in {"parsed.txt", "index.json"} else safe


class AISourceStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _entry(self, module_id: str, attachment_id: str, owner_id: str, project_id: str = "") -> Path:
        module = _part(module_id, "助手模块标识")
        if not _ATTACHMENT.fullmatch(attachment_id):
            raise ValueError("非法附件标识")
        project = project_id if project_id and _PROJECT.fullmatch(project_id) else None
        if project_id and project is None:
            raise ValueError("非法项目标识")
        project = project or "workspace"
        path = (self.root / module / project / _owner(owner_id) / attachment_id).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("附件目录越界")
        return path

    @staticmethod
    def _commit(entry: Path, filename: str, raw: bytes, parsed: dict, content_type: str) -> None:
        entry.parent.mkdir(parents=True, exist_ok=True)
        temporary = entry.with_name(f".{entry.name}.partial")
        try:
            temporary.mkdir()
            (temporary / _filename(filename)).write_bytes(raw)
            (temporary / "parsed.txt").write_text(str(parsed["text"]), encoding="utf-8")
            (temporary / "index.json").write_text(json.dumps({
                "attachment_id": entry.name, "filename": filename, "content_type": content_type,
                "file_type": parsed["file_type"], "chars": parsed["chars"],
                "truncated": parsed["truncated"],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(entry)
        except BaseException:
            if temporary.exists():
                for child in temporary.iterdir():
                    child.unlink()
                temporary.rmdir()
            raise

    async def put(self, *, module_id: str, project_id: str, owner_id: str,
                  filename: str, raw: bytes, parsed: dict, content_type: str) -> dict:
        attachment_id = uuid4().hex
        entry = self._entry(module_id, attachment_id, owner_id, project_id)
        await asyncio.to_thread(self._commit, entry, filename, raw, parsed, content_type)
        return {
            **parsed, "attachment_id": attachment_id, "module_id": module_id,
            "project_id": project_id or None, "persisted": True,
            "download_url": f"/api/ai-sources/{attachment_id}/download?module_id={module_id}",
        }

    async def get(self, *, module_id: str, attachment_id: str, owner_id: str) -> dict:
        module = _part(module_id, "助手模块标识")
        if not _ATTACHMENT.fullmatch(attachment_id):
            raise ValueError("非法附件标识")
        def read() -> dict:
            # A globally unique id may be loaded without choosing another
            # project. Both directories must remain inside this owner+module.
            entries = [entry for entry in (self.root / module).glob(f"*/{_owner(owner_id)}/{attachment_id}")
                       if entry.is_dir() and entry.resolve().is_relative_to(self.root)]
            if len(entries) != 1:
                raise FileNotFoundError(attachment_id)
            entry = entries[0]
            metadata = json.loads((entry / "index.json").read_text(encoding="utf-8"))
            return {**metadata, "text": (entry / "parsed.txt").read_text(encoding="utf-8"),
                    "path": str(entry / _filename(metadata["filename"]))}
        try:
            return await asyncio.to_thread(read)
        except (OSError, ValueError, TypeError) as error:
            raise FileNotFoundError(attachment_id) from error

    async def list(self, *, module_id: str, project_id: str, owner_id: str) -> list[dict]:
        parent = self._entry(module_id, "0" * 32, owner_id, project_id).parent
        def read() -> list[dict]:
            if not parent.is_dir():
                return []
            result = [json.loads((child / "index.json").read_text(encoding="utf-8"))
                      for child in parent.iterdir() if child.is_dir() and (child / "index.json").is_file()]
            return sorted(result, key=lambda item: item["created_at"], reverse=True)
        return await asyncio.to_thread(read)


def get_ai_source_store() -> AISourceStore:
    from deeptutor.services.storage.attachment_store import _attachment_root

    return AISourceStore(_attachment_root().parent / "ai-sources")
