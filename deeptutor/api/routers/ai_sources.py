"""Parse and persist attachments for the authenticated user's selected assistant."""
from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from deeptutor.multi_user.context import get_current_user
from deeptutor.services.storage.ai_source_store import AISourceStore, get_ai_source_store
from deeptutor.testlab_backend.utils.exceptions import BadRequestException
from deeptutor.testlab_backend.utils.file_parser import MAX_FILE_SIZE, extract_text_from_upload

router = APIRouter()


def _store() -> AISourceStore:
    return get_ai_source_store()


@router.post("/parse-file", summary="Parse and save an AI assistant's image or document")
async def parse_assistant_source(
    file: UploadFile = File(...),
    module_id: str = Form(default="chat_agent"),
    project_id: str = Form(default=""),
) -> dict:
    filename = file.filename or ""
    raw = await file.read(MAX_FILE_SIZE + 1)
    if len(raw) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="文件大小超过20MB限制")
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    try:
        parsed = await extract_text_from_upload(
            filename, raw, pdf_mode="vision" if ext == ".pdf" else "text",
        )
        return await _store().put(
            module_id=module_id, project_id=project_id.strip(),
            owner_id=get_current_user().id, filename=filename, raw=raw,
            parsed=parsed, content_type=file.content_type or "application/octet-stream",
        )
    except BadRequestException as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="附件保存失败，请稍后重试") from exc


@router.get("/{attachment_id}", summary="Read an assistant's saved parsed source")
async def read_assistant_source(attachment_id: str, module_id: str) -> dict:
    try:
        result = await _store().get(
            module_id=module_id, attachment_id=attachment_id, owner_id=get_current_user().id,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="当前模块中找不到该附件") from exc
    result.pop("path", None)
    return {**result, "module_id": module_id, "persisted": True}


@router.get("/{attachment_id}/download", summary="Download an assistant's saved original file")
async def download_assistant_source(attachment_id: str, module_id: str) -> FileResponse:
    try:
        result = await _store().get(
            module_id=module_id, attachment_id=attachment_id, owner_id=get_current_user().id,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="当前模块中找不到该附件") from exc
    return FileResponse(result["path"], filename=result["filename"], media_type=result["content_type"])
