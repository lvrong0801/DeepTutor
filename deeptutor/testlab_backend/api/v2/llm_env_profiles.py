"""LLM 环境凭证档案路由

项目级档案 CRUD:name + base_url + model + api_key 三件套。
perf llm 场景经 config.llm_env_profile_id 引用,执行时以档案为准解析
(根治"场景空 key 回退到错误环境钥匙"类错误)。
api_key 出参一律遮蔽;PATCH 传遮蔽值则保留原值。
"""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.api.v2.perf_tests import _next_identifier, _resolve_project
from deeptutor.testlab_backend.models.llm_env_profile import LlmEnvProfile
from deeptutor.testlab_backend.models.perf_test import PerfScenario
from deeptutor.testlab_backend.models.project import Project

router = APIRouter()


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str = Field(min_length=1)
    description: Optional[str] = None


class ProfilePatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    base_url: Optional[str] = Field(None, min_length=1, max_length=500)
    model: Optional[str] = Field(None, min_length=1, max_length=200)
    api_key: Optional[str] = None
    description: Optional[str] = None


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "****"
    return f"{key[:5]}...{key[-4:]}"


def _out(p: LlmEnvProfile) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "identifier": p.identifier,
        "name": p.name,
        "base_url": p.base_url,
        "model": p.model,
        "api_key": _mask_key(p.api_key),
        "description": p.description,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


async def _get_profile(db, project: Project, profile_id: UUID) -> LlmEnvProfile:
    p = await db.get(LlmEnvProfile, profile_id)
    if not p or p.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "环境档案不存在")
    return p


@router.get("/projects/{project_identifier}/llm-env-profiles")
async def list_profiles(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    search: Optional[str] = None,
):
    project = await _resolve_project(db, project_identifier)
    conds = [LlmEnvProfile.project_id == project.id]
    if search:
        like = f"%{search}%"
        conds.append(or_(LlmEnvProfile.name.ilike(like), LlmEnvProfile.base_url.ilike(like)))
    rows = (
        await db.execute(select(LlmEnvProfile).where(*conds).order_by(LlmEnvProfile.identifier))
    ).scalars().all()
    return {"total": len(rows), "items": [_out(p) for p in rows]}


@router.post("/projects/{project_identifier}/llm-env-profiles", status_code=status.HTTP_201_CREATED)
async def create_profile(
    project_identifier: str,
    payload: ProfileIn,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    p = LlmEnvProfile(
        project_id=project.id,
        user_id=current_user_id,
        identifier=await _next_identifier(db, project.id, LlmEnvProfile, "LE"),
        name=payload.name.strip(),
        base_url=payload.base_url.strip().rstrip("/"),
        model=payload.model.strip(),
        api_key=payload.api_key.strip(),
        description=payload.description or None,
    )
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return _out(p)


@router.patch("/projects/{project_identifier}/llm-env-profiles/{profile_id}")
async def update_profile(
    project_identifier: str,
    profile_id: UUID,
    payload: ProfilePatch,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    p = await _get_profile(db, project, profile_id)
    if payload.name is not None:
        p.name = payload.name.strip()
    if payload.base_url is not None:
        p.base_url = payload.base_url.strip().rstrip("/")
    if payload.model is not None:
        p.model = payload.model.strip()
    if payload.api_key is not None:
        key = payload.api_key.strip()
        # 回显的是遮蔽值:未改动则不覆盖
        if key and "..." not in key and not key.startswith("****"):
            p.api_key = key
    if payload.description is not None:
        p.description = payload.description or None
    await db.commit()
    await db.refresh(p)
    return _out(p)


@router.delete("/projects/{project_identifier}/llm-env-profiles/{profile_id}")
async def delete_profile(
    project_identifier: str,
    profile_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    p = await _get_profile(db, project, profile_id)
    rows = (await db.execute(
        select(PerfScenario.identifier, PerfScenario.config)
        .where(PerfScenario.project_id == project.id)
    )).all()
    refs = [ident for ident, cfg in rows if (cfg or {}).get("llm_env_profile_id") == str(p.id)]
    if refs:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"档案被 {len(refs)} 个场景引用({', '.join(refs[:5])}),请先在这些场景中改绑",
        )
    await db.delete(p)
    await db.commit()
    return {"deleted": True, "identifier": p.identifier}
