"""
AI 用例设计功能域查询/写入服务

供 REST 路由使用:批次、场景、测试点、用例库、文档的 CRUD 与过滤查询。
"""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import BigInteger, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.testcase_gen import (
    TCAnalysisBatch,
    TCDocument,
    TCLibraryCase,
    TCScenario,
    TCTestPoint,
)
from deeptutor.testlab_backend.utils.exceptions import BadRequestException, NotFoundException


async def resolve_project(db: AsyncSession, project_identifier: str) -> Project:
    project = (
        await db.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()
    if not project:
        raise NotFoundException(message=f"项目不存在: {project_identifier}", resource_type="Project")
    return project


def batch_to_dict(b: TCAnalysisBatch, reviewed: int | None = None, pending: int | None = None) -> dict:
    return {
        "id": str(b.id),
        "objective": b.objective,
        "mode": b.mode,
        "status": b.status,
        "sources": b.sources or [],
        "requested_count": b.requested_count,
        "case_types": b.case_types or [],
        "priority_bias": b.priority_bias,
        "scenario_count": b.scenario_count,
        "point_count": b.point_count,
        "case_count": b.case_count,
        "case_version": b.case_version,
        "reviewed_count": reviewed,
        "pending_count": pending,
        "task_id": str(b.task_id) if b.task_id else None,
        "error": b.error,
        "created_at": b.created_at.isoformat() if b.created_at else None,
        "updated_at": b.updated_at.isoformat() if b.updated_at else None,
    }


def scenario_to_dict(s: TCScenario) -> dict:
    return {
        "id": str(s.id),
        "batch_id": str(s.batch_id),
        "seq": s.seq,
        "name": s.name,
        "module": s.module,
        "flow_kind": s.flow_kind,
        "actors": s.actors or [],
    }


def point_to_dict(p: TCTestPoint) -> dict:
    return {
        "id": str(p.id),
        "batch_id": str(p.batch_id),
        "scenario_id": str(p.scenario_id) if p.scenario_id else None,
        "module": p.module,
        "title": p.title,
        "intent": p.intent,
        "test_category": p.test_category,
        "priority_suggested": p.priority_suggested,
        "design_methods": p.design_methods or [],
        "source_quotes": p.source_quotes or [],
        "review_state": p.review_state,
        "review_comment": p.review_comment,
        "expert_verdict": p.expert_verdict,
        "expert_comment": p.expert_comment,
        "expert_reviewed_at": p.expert_reviewed_at.isoformat() if p.expert_reviewed_at else None,
        "is_manual": p.is_manual,
        "case_version": p.case_version,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def case_to_dict(c: TCLibraryCase) -> dict:
    return {
        "id": str(c.id),
        "batch_id": str(c.batch_id) if c.batch_id else None,
        "case_no": c.case_no,
        "title": c.title,
        "module": c.module,
        "sub_module": c.sub_module,
        "feature_point": c.feature_point,
        "case_type": c.case_type,
        "test_category": c.test_category,
        "priority": c.priority,
        "design_methods": c.design_methods or [],
        "preconditions": c.preconditions,
        "steps": c.steps or [],
        "expected_result": c.expected_result,
        "test_data": c.test_data,
        "related_interface": c.related_interface,
        "remarks": c.remarks,
        "requirement_ref": c.requirement_ref,
        "source_quotes": c.source_quotes or [],
        "point_ids": c.point_ids or [],
        "status": c.status,
        "requirement_changed": c.requirement_changed,
        "case_version": c.case_version,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def document_to_dict(d: TCDocument) -> dict:
    return {
        "id": str(d.id),
        "title": d.title,
        "content": d.content,
        "source": d.source,
        "template_key": d.template_key,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


class TestcaseGenService:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ---------- 批次 / 版本管理 ----------

    async def next_case_version(self, project_id: UUID) -> int:
        """项目下一个用例版本号(≥ 已用最大版本 + 1;无历史则从 1 起)"""
        mx = (
            await self.db.execute(
                select(func.max(TCAnalysisBatch.case_version)).where(
                    TCAnalysisBatch.project_id == project_id,
                    TCAnalysisBatch.case_version.isnot(None),
                )
            )
        ).scalar_one()
        lib_mx = (
            await self.db.execute(
                select(func.max(TCLibraryCase.case_version)).where(
                    TCLibraryCase.project_id == project_id,
                    TCLibraryCase.case_version.isnot(None),
                )
            )
        ).scalar_one()
        base = max(mx or 0, lib_mx or 0)
        return base + 1

    async def list_versions(self, project_id: UUID) -> list[dict]:
        """项目在用版本列表(按版本号排序,含每版本的批次数/测试点数/用例数/最新时间)"""
        batch_rows = (
            await self.db.execute(
                select(
                    TCAnalysisBatch.case_version,
                    func.count(TCAnalysisBatch.id).label("batches"),
                    func.max(TCAnalysisBatch.created_at).label("latest"),
                )
                .where(
                    TCAnalysisBatch.project_id == project_id,
                    TCAnalysisBatch.case_version.isnot(None),
                )
                .group_by(TCAnalysisBatch.case_version)
            )
        ).all()
        point_rows = (
            await self.db.execute(
                select(TCTestPoint.case_version, func.count(TCTestPoint.id))
                .join(TCAnalysisBatch, TCTestPoint.batch_id == TCAnalysisBatch.id)
                .where(
                    TCAnalysisBatch.project_id == project_id,
                    TCTestPoint.case_version.isnot(None),
                )
                .group_by(TCTestPoint.case_version)
            )
        ).all()
        case_rows = (
            await self.db.execute(
                select(TCLibraryCase.case_version, func.count(TCLibraryCase.id))
                .where(
                    TCLibraryCase.project_id == project_id,
                    TCLibraryCase.case_version.isnot(None),
                )
                .group_by(TCLibraryCase.case_version)
            )
        ).all()
        points_map = {v: c for v, c in point_rows}
        cases_map = {v: c for v, c in case_rows}
        out = []
        for ver, batches, latest in batch_rows:
            out.append(
                {
                    "case_version": ver,
                    "batches": int(batches),
                    "points": int(points_map.get(ver, 0)),
                    "cases": int(cases_map.get(ver, 0)),
                    "latest_at": latest.isoformat() if latest else None,
                }
            )
        out.sort(key=lambda x: x["case_version"])
        return out

    async def update_batch_version(self, project_id: UUID, batch_id: UUID, case_version: int | None) -> dict:
        """把批次(连同其测试点/用例)归档到指定版本;case_version None 表示清除版本标记"""
        batch = await self.get_batch(project_id, batch_id)
        batch.case_version = case_version
        await self.db.execute(
            TCTestPoint.__table__.update()
            .where(TCTestPoint.batch_id == batch.id)
            .values(case_version=case_version)
        )
        await self.db.execute(
            TCLibraryCase.__table__.update()
            .where(TCLibraryCase.batch_id == batch.id)
            .values(case_version=case_version)
        )
        await self.db.commit()
        await self.db.refresh(batch)
        return batch_to_dict(batch)

    async def list_batches(self, project_id: UUID, limit: int = 30) -> list[dict]:
        rows = (
            await self.db.execute(
                select(TCAnalysisBatch)
                .where(TCAnalysisBatch.project_id == project_id)
                .order_by(TCAnalysisBatch.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        result = []
        for b in rows:
            counts = await self._batch_review_counts(b.id)
            result.append(batch_to_dict(b, **counts))
        return result

    async def get_batch(self, project_id: UUID, batch_id: UUID) -> TCAnalysisBatch:
        row = await self.db.get(TCAnalysisBatch, batch_id)
        if not row or row.project_id != project_id:
            raise NotFoundException(message="分析批次不存在", resource_type="TCAnalysisBatch")
        return row

    async def get_batch_detail(self, project_id: UUID, batch_id: UUID) -> dict:
        batch = await self.get_batch(project_id, batch_id)
        scenarios = (
            await self.db.execute(
                select(TCScenario).where(TCScenario.batch_id == batch.id).order_by(TCScenario.seq)
            )
        ).scalars().all()
        counts = await self._batch_review_counts(batch.id)
        return {
            **batch_to_dict(batch, **counts),
            "scenarios": [scenario_to_dict(s) for s in scenarios],
        }

    async def delete_batch(self, project_id: UUID, batch_id: UUID) -> None:
        batch = await self.get_batch(project_id, batch_id)
        await self.db.delete(batch)
        await self.db.commit()

    async def _batch_review_counts(self, batch_id: UUID) -> dict:
        rows = (
            await self.db.execute(
                select(TCTestPoint.review_state, func.count())
                .where(TCTestPoint.batch_id == batch_id)
                .group_by(TCTestPoint.review_state)
            )
        ).all()
        state_map = {state: cnt for state, cnt in rows}
        pending = state_map.get("pending", 0)
        reviewed = sum(cnt for state, cnt in rows) - pending
        return {"reviewed": reviewed, "pending": pending}

    # ---------- 场景 ----------

    async def get_scenario(self, project_id: UUID, scenario_id: UUID) -> dict:
        row = await self.db.get(TCScenario, scenario_id)
        if not row:
            raise NotFoundException(message="场景不存在", resource_type="TCScenario")
        batch = await self.db.get(TCAnalysisBatch, row.batch_id)
        if not batch or batch.project_id != project_id:
            raise NotFoundException(message="场景不存在", resource_type="TCScenario")
        data = scenario_to_dict(row)
        points = (
            await self.db.execute(
                select(TCTestPoint).where(TCTestPoint.scenario_id == row.id)
            )
        ).scalars().all()
        data["points"] = [point_to_dict(p) for p in points]
        return data

    async def delete_scenario(self, project_id: UUID, scenario_id: UUID) -> None:
        row = await self.db.get(TCScenario, scenario_id)
        if not row:
            raise NotFoundException(message="场景不存在", resource_type="TCScenario")
        batch = await self.db.get(TCAnalysisBatch, row.batch_id)
        if not batch or batch.project_id != project_id:
            raise NotFoundException(message="场景不存在", resource_type="TCScenario")
        # 场景下测试点归入"跨场景/通用"
        points = (
            await self.db.execute(
                select(TCTestPoint).where(TCTestPoint.scenario_id == row.id)
            )
        ).scalars().all()
        for p in points:
            p.scenario_id = None
        await self.db.delete(row)
        await self.db.commit()

    # ---------- 测试点 ----------

    async def list_points(
        self,
        project_id: UUID,
        batch_id: UUID | None = None,
        scenario_id: UUID | None = None,
        review_state: str | None = None,
        test_category: str | None = None,
        case_version: int | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        query = (
            select(TCTestPoint)
            .join(TCAnalysisBatch, TCTestPoint.batch_id == TCAnalysisBatch.id)
            .where(TCAnalysisBatch.project_id == project_id)
        )
        if batch_id:
            query = query.where(TCTestPoint.batch_id == batch_id)
        if case_version is not None:
            query = query.where(TCTestPoint.case_version == case_version)
        if scenario_id:
            query = query.where(TCTestPoint.scenario_id == scenario_id)
        if review_state:
            query = query.where(TCTestPoint.review_state == review_state)
        if test_category:
            query = query.where(TCTestPoint.test_category == test_category)
        if q:
            like = f"%{q}%"
            query = query.where(or_(TCTestPoint.title.ilike(like), TCTestPoint.intent.ilike(like)))
        total = (
            await self.db.execute(select(func.count()).select_from(query.subquery()))
        ).scalar_one()
        rows = (
            await self.db.execute(
                query.order_by(TCTestPoint.created_at).limit(limit).offset(offset)
            )
        ).scalars().all()
        return [point_to_dict(p) for p in rows], total

    async def create_point(self, project_id: UUID, data: dict) -> dict:
        batch = await self.get_batch(project_id, UUID(data["batch_id"]))
        point = TCTestPoint(
            batch_id=batch.id,
            scenario_id=UUID(data["scenario_id"]) if data.get("scenario_id") else None,
            module=data.get("module"),
            title=data["title"][:500],
            intent=data.get("intent"),
            test_category=data.get("test_category") or "functional",
            priority_suggested=data.get("priority_suggested") or "P2",
            design_methods=data.get("design_methods") or [],
            source_quotes=data.get("source_quotes") or [],
            review_state="approved" if data.get("auto_approve") else "pending",
            is_manual=True,
        )
        self.db.add(point)
        batch.point_count = (batch.point_count or 0) + 1
        await self.db.commit()
        await self.db.refresh(point)
        return point_to_dict(point)

    async def update_point(self, project_id: UUID, point_id: UUID, data: dict) -> dict:
        point = await self._get_point(project_id, point_id)
        editable = ["title", "intent", "module", "test_category", "priority_suggested",
                    "design_methods", "source_quotes", "scenario_id"]
        for key in editable:
            if key in data and data[key] is not None:
                value = data[key]
                if key == "scenario_id":
                    value = UUID(str(value)) if value else None
                setattr(point, key, value)
        if point.review_state in ("pending", "rejected"):
            point.review_state = "edited"
        await self.db.commit()
        await self.db.refresh(point)
        return point_to_dict(point)

    async def review_points(self, project_id: UUID, ids: list[UUID], action: str, comment: str = "") -> int:
        mapping = {"approve": "approved", "reject": "rejected"}
        target = mapping.get(action)
        if not target:
            raise BadRequestException(message=f"不支持的评审动作: {action}")
        updated = 0
        for pid in ids:
            point = await self._get_point_or_none(project_id, pid)
            if not point:
                continue
            point.review_state = target
            point.review_comment = comment or None
            updated += 1
        await self.db.commit()
        return updated

    async def delete_points(self, project_id: UUID, ids: list[UUID]) -> int:
        deleted = 0
        for pid in ids:
            point = await self._get_point_or_none(project_id, pid)
            if not point:
                continue
            batch = await self.db.get(TCAnalysisBatch, point.batch_id)
            if batch and batch.point_count:
                batch.point_count = max(0, batch.point_count - 1)
            await self.db.delete(point)
            deleted += 1
        await self.db.commit()
        return deleted

    async def clear_points(self, project_id: UUID, batch_id: UUID) -> int:
        batch = await self.get_batch(project_id, batch_id)
        rows = (
            await self.db.execute(select(TCTestPoint).where(TCTestPoint.batch_id == batch.id))
        ).scalars().all()
        for p in rows:
            await self.db.delete(p)
        batch.point_count = 0
        await self.db.commit()
        return len(rows)

    async def move_points(self, project_id: UUID, ids: list[UUID], scenario_id: UUID | None) -> int:
        if scenario_id is not None:
            row = await self.db.get(TCScenario, scenario_id)
            if not row:
                raise NotFoundException(message="场景不存在", resource_type="TCScenario")
            batch = await self.db.get(TCAnalysisBatch, row.batch_id)
            if not batch or batch.project_id != project_id:
                raise NotFoundException(message="场景不存在", resource_type="TCScenario")
        updated = 0
        for pid in ids:
            point = await self._get_point_or_none(project_id, pid)
            if not point:
                continue
            point.scenario_id = scenario_id
            updated += 1
        await self.db.commit()
        return updated

    async def _get_point(self, project_id: UUID, point_id: UUID) -> TCTestPoint:
        point = await self._get_point_or_none(project_id, point_id)
        if not point:
            raise NotFoundException(message="测试点不存在", resource_type="TCTestPoint")
        return point

    async def _get_point_or_none(self, project_id: UUID, point_id: UUID) -> TCTestPoint | None:
        point = await self.db.get(TCTestPoint, point_id)
        if not point:
            return None
        batch = await self.db.get(TCAnalysisBatch, point.batch_id)
        if not batch or batch.project_id != project_id:
            return None
        return point

    # ---------- 用例库 ----------

    async def list_cases(
        self,
        project_id: UUID,
        batch_id: UUID | None = None,
        module: str | None = None,
        case_type: str | None = None,
        test_category: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        stale: bool = False,
        case_version: int | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        query = select(TCLibraryCase).where(TCLibraryCase.project_id == project_id)
        if batch_id:
            query = query.where(TCLibraryCase.batch_id == batch_id)
        if case_version is not None:
            query = query.where(TCLibraryCase.case_version == case_version)
        if module:
            query = query.where(TCLibraryCase.module == module)
        if case_type:
            query = query.where(TCLibraryCase.case_type == case_type)
        if test_category:
            query = query.where(TCLibraryCase.test_category == test_category)
        if priority:
            query = query.where(TCLibraryCase.priority == priority)
        if status:
            query = query.where(TCLibraryCase.status == status)
        if stale:
            query = query.where(TCLibraryCase.requirement_changed.is_(True))
        if q:
            like = f"%{q}%"
            query = query.where(or_(TCLibraryCase.title.ilike(like), TCLibraryCase.requirement_ref.ilike(like)))
        total = (
            await self.db.execute(select(func.count()).select_from(query.subquery()))
        ).scalar_one()
        # 按用例编号数字部分正序(TC-002 排在 TC-010 前),无编号或非数字编号的排最后
        numeric_no = func.substring(TCLibraryCase.case_no, r"(\d+)$")
        rows = (
            await self.db.execute(
                query.order_by(
                    func.cast(numeric_no, BigInteger).nulls_last(),
                    TCLibraryCase.case_no.nulls_last(),
                    TCLibraryCase.created_at,
                )
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        return [case_to_dict(c) for c in rows], total

    async def get_case(self, project_id: UUID, case_id: UUID) -> dict:
        row = await self._get_case(project_id, case_id)
        return case_to_dict(row)

    async def get_cases_by_ids(self, project_id: UUID, ids: list[UUID]) -> list[dict]:
        if not ids:
            return []
        rows = (
            await self.db.execute(
                select(TCLibraryCase).where(
                    TCLibraryCase.project_id == project_id,
                    TCLibraryCase.id.in_(ids),
                )
            )
        ).scalars().all()
        order = {cid: i for i, cid in enumerate(ids)}
        rows = sorted(rows, key=lambda r: order.get(r.id, len(order)))
        return [case_to_dict(c) for c in rows]

    async def _next_case_no(self, project_id: UUID, module: str | None = None) -> str:
        """手工新建用例的编号:与流水线同一规则 TC-模块缩写-三位序号。

        无模块名时退化为项目内全局序号,仍保证同模块接续、不撞号。
        """
        from deeptutor.testlab_backend.services.testcase_pipeline import (
            _load_case_no_state,
            _next_case_no as _build_case_no,
        )

        abbrs, seqs = await _load_case_no_state(self.db, project_id)
        return _build_case_no((module or "").strip(), None, abbrs, seqs)

    async def create_case(self, project_id: UUID, user_id: UUID, data: dict) -> dict:
        case_no = (data.get("case_no") or "").strip() or await self._next_case_no(
            project_id, data.get("module")
        )
        batch_id = UUID(data["batch_id"]) if data.get("batch_id") else None
        # 显式传 case_version 优先;否则继承批次的版本
        case_version = data.get("case_version")
        if case_version is None and batch_id is not None:
            batch = await self.db.get(TCAnalysisBatch, batch_id)
            if batch is not None:
                case_version = batch.case_version
        row = TCLibraryCase(
            project_id=project_id,
            user_id=user_id,
            batch_id=batch_id,
            case_no=case_no[:50],
            title=data["title"][:500],
            module=data.get("module"),
            sub_module=data.get("sub_module"),
            feature_point=data.get("feature_point"),
            case_type=data.get("case_type") or "functional",
            test_category=data.get("test_category") or "functional",
            priority=data.get("priority") or "P2",
            design_methods=data.get("design_methods") or [],
            preconditions=data.get("preconditions"),
            steps=data.get("steps") or [],
            expected_result=data.get("expected_result"),
            test_data=data.get("test_data"),
            related_interface=data.get("related_interface"),
            remarks=data.get("remarks"),
            requirement_ref=data.get("requirement_ref"),
            source_quotes=data.get("source_quotes") or [],
            point_ids=data.get("point_ids") or [],
            status=data.get("status") or "draft",
            case_version=case_version,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return case_to_dict(row)

    async def update_case(self, project_id: UUID, case_id: UUID, data: dict) -> dict:
        row = await self._get_case(project_id, case_id)
        editable = ["case_no", "title", "module", "sub_module", "feature_point",
                    "case_type", "test_category", "priority",
                    "design_methods", "preconditions", "steps", "expected_result",
                    "test_data", "related_interface", "remarks",
                    "requirement_ref", "source_quotes", "status", "case_version"]
        for key in editable:
            if key in data and data[key] is not None:
                setattr(row, key, data[key])
        await self.db.commit()
        await self.db.refresh(row)
        return case_to_dict(row)

    async def set_case_status(self, project_id: UUID, ids: list[UUID], status: str) -> int:
        if status not in ("draft", "adopted", "archived"):
            raise BadRequestException(message=f"不支持的用例状态: {status}")
        updated = 0
        for cid in ids:
            row = await self._get_case_or_none(project_id, cid)
            if not row:
                continue
            row.status = status
            updated += 1
        await self.db.commit()
        return updated

    async def delete_cases(self, project_id: UUID, ids: list[UUID]) -> int:
        deleted = 0
        for cid in ids:
            row = await self._get_case_or_none(project_id, cid)
            if not row:
                continue
            await self.db.delete(row)
            deleted += 1
        await self.db.commit()
        return deleted

    async def _get_case(self, project_id: UUID, case_id: UUID) -> TCLibraryCase:
        row = await self._get_case_or_none(project_id, case_id)
        if not row:
            raise NotFoundException(message="用例不存在", resource_type="TCLibraryCase")
        return row

    async def _get_case_or_none(self, project_id: UUID, case_id: UUID) -> TCLibraryCase | None:
        row = await self.db.get(TCLibraryCase, case_id)
        if not row or row.project_id != project_id:
            return None
        return row

    # ---------- 统计 ----------

    async def list_modules(self, project_id: UUID) -> list[str]:
        rows = (
            await self.db.execute(
                select(TCLibraryCase.module)
                .where(TCLibraryCase.project_id == project_id, TCLibraryCase.module.isnot(None))
                .distinct()
            )
        ).scalars().all()
        return sorted(m for m in rows if m)

    async def stats(self, project_id: UUID, case_version: int | None = None) -> dict:
        scope = [TCLibraryCase.project_id == project_id]
        if case_version is not None:
            scope.append(TCLibraryCase.case_version == case_version)
        status_rows = (
            await self.db.execute(
                select(TCLibraryCase.status, func.count())
                .where(*scope)
                .group_by(TCLibraryCase.status)
            )
        ).all()
        status_map = {state: cnt for state, cnt in status_rows}
        module_count = (
            await self.db.execute(
                select(func.count(func.distinct(TCLibraryCase.module)))
                .where(*scope, TCLibraryCase.module.isnot(None))
            )
        ).scalar_one()
        batch_count = (
            await self.db.execute(
                select(func.count()).select_from(TCAnalysisBatch)
                .where(TCAnalysisBatch.project_id == project_id)
            )
        ).scalar_one()
        stale_count = (
            await self.db.execute(
                select(func.count()).select_from(TCLibraryCase)
                .where(*scope, TCLibraryCase.requirement_changed.is_(True))
            )
        ).scalar_one()
        total = sum(status_map.values())
        return {
            "total": total,
            "modules": module_count,
            "batches": batch_count,
            "stale": stale_count,
            "by_status": {
                "draft": status_map.get("draft", 0),
                "adopted": status_map.get("adopted", 0),
                "archived": status_map.get("archived", 0),
            },
        }

    # ---------- 文档 ----------

    async def list_documents(self, project_id: UUID) -> list[dict]:
        rows = (
            await self.db.execute(
                select(TCDocument)
                .where(TCDocument.project_id == project_id)
                .order_by(TCDocument.updated_at.desc().nulls_last(), TCDocument.created_at.desc())
            )
        ).scalars().all()
        return [document_to_dict(d) for d in rows]

    async def get_document(self, project_id: UUID, document_id: UUID) -> dict:
        row = await self._get_document(project_id, document_id)
        return document_to_dict(row)

    async def create_document(self, project_id: UUID, user_id: UUID, data: dict) -> dict:
        row = TCDocument(
            project_id=project_id,
            user_id=user_id,
            title=(data.get("title") or None),
            content=data.get("content") or "",
            source=data.get("source") or "manual",
            template_key=data.get("template_key"),
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return document_to_dict(row)

    async def update_document(self, project_id: UUID, document_id: UUID, data: dict) -> dict:
        row = await self._get_document(project_id, document_id)
        if "title" in data:
            row.title = data["title"] or None
        if "content" in data and data["content"] is not None:
            row.content = data["content"]
        row.updated_at = datetime.now(timezone.utc)
        await self.db.commit()
        await self.db.refresh(row)
        return document_to_dict(row)

    async def delete_document(self, project_id: UUID, document_id: UUID) -> None:
        row = await self._get_document(project_id, document_id)
        await self.db.delete(row)
        await self.db.commit()

    async def _get_document(self, project_id: UUID, document_id: UUID) -> TCDocument:
        row = await self.db.get(TCDocument, document_id)
        if not row or row.project_id != project_id:
            raise NotFoundException(message="文档不存在", resource_type="TCDocument")
        return row
