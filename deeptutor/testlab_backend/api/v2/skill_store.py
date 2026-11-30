"""技能库路由

- GET    /skills                 统一列表(内置 .claude/skills + skill-store 安装包),含 agent 绑定
- POST   /skills/install         从 git 仓库克隆安装(支持 GitHub /tree/<branch>/<subdir> 链接)
- POST   /skills/upload          上传 zip 安装
- GET    /skills/{slug}/content  查看 SKILL.md 内容
- PUT    /skills/{slug}/bindings 设置 agent 绑定(同步进各 agent 的 skills 目录,新会话生效)
- DELETE /skills/{slug}          卸载安装包(内置技能不可卸载)
- GET    /skills/agents          可绑定的 agent 列表
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.skill_package import SkillPackage
from deeptutor.testlab_backend.services import skill_store_service as svc

router = APIRouter()


class InstallGitIn(BaseModel):
    url: str = Field(min_length=4, max_length=500)
    subdir: Optional[str] = Field(None, max_length=300)


class BindingsIn(BaseModel):
    agents: list[str] = Field(default_factory=list)


def _err(e: Exception) -> HTTPException:
    if isinstance(e, KeyError):
        return HTTPException(404, str(e))
    return HTTPException(400, str(e))


@router.get("/agents")
async def list_agents(_: CurrentUserIdDep):
    return {"items": svc.list_agents()}


@router.get("")
async def list_skills(db: DbSessionDep, _: CurrentUserIdDep):
    bindings = await svc.list_skill_bindings(db)
    builtin = svc.scan_builtin_skills()
    store_rows = (await db.execute(select(SkillPackage).order_by(SkillPackage.slug))).scalars().all()

    items: list[dict] = []
    for r in store_rows:
        items.append(
            {
                "slug": r.slug,
                "name": r.name,
                "description": r.description,
                "license": r.license,
                "source_type": r.source_type,
                "source_url": r.source_url,
                "source_ref": r.source_ref,
                "group": None,
                "group_agent": None,
                "agents": sorted(bindings.get(r.slug, [])),
                "removable": True,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    for b in builtin:
        b["agents"] = sorted(set(bindings.get(b["slug"], [])) | ({b["group_agent"]} if b["group_agent"] else set()))
        b["removable"] = False
        b["created_at"] = None
        items.append(b)
    return {"items": items, "total": len(items)}


@router.post("/install")
async def install_git(db: DbSessionDep, _: CurrentUserIdDep, body: InstallGitIn):
    try:
        installed = await svc.install_from_git(db, body.url, body.subdir)
        await db.commit()
    except (ValueError, KeyError) as e:
        await db.rollback()
        raise _err(e)
    return {"installed": installed, "count": len(installed)}


@router.post("/upload")
async def install_upload(db: DbSessionDep, _: CurrentUserIdDep, file: UploadFile):
    if file.filename and not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "仅支持 zip 压缩包")
    content = await file.read()
    if len(content) > 30 * 1024 * 1024:
        raise HTTPException(400, "压缩包超过 30MB")
    try:
        installed = await svc.install_from_upload(db, file.filename or "upload.zip", content)
        await db.commit()
    except (ValueError, KeyError) as e:
        await db.rollback()
        raise _err(e)
    return {"installed": installed, "count": len(installed)}


@router.get("/{slug:path}/content")
async def skill_content(_: CurrentUserIdDep, slug: str):
    text = svc.read_skill_content(slug)
    if text is None:
        raise HTTPException(404, "技能不存在或无 SKILL.md")
    return {"slug": slug, "content": text}


@router.put("/{slug:path}/bindings")
async def set_bindings(db: DbSessionDep, _: CurrentUserIdDep, slug: str, body: BindingsIn):
    try:
        result = await svc.set_skill_bindings(db, slug, body.agents)
        await db.commit()
    except (ValueError, KeyError) as e:
        await db.rollback()
        raise _err(e)
    return result


@router.delete("/{slug:path}")
async def uninstall(db: DbSessionDep, _: CurrentUserIdDep, slug: str):
    try:
        await svc.uninstall_skill(db, slug)
        await db.commit()
    except (ValueError, KeyError) as e:
        await db.rollback()
        raise _err(e)
    return {"deleted": True}
