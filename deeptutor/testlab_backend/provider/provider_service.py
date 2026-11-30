"""Atomic authorization, idempotency and single-TestCase operations."""

import hashlib
import json
from datetime import datetime, timezone
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.test_case import TestCase
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.provider.contracts import (
    CreateArguments, LookupArguments, PLUGIN_ID, ProviderRequest, UpdateArguments,
    canonical_bytes, utc_wire_datetime,
)
from deeptutor.testlab_backend.provider.errors import conflict, not_found, permission_denied, unavailable
from deeptutor.testlab_backend.provider.models import DomainOperationCall, DomainRunGrant
from deeptutor.testlab_backend.schemas.test_case import TestCaseInfo
from deeptutor.testlab_backend.security.permissions import can_edit_project, can_view_project
from deeptutor.testlab_backend.services.test_case_service import TestCaseService
from deeptutor.testlab_backend.utils.exceptions import BadRequestException, ConflictException, NotFoundException


def credential_is_active(grant: DomainRunGrant) -> bool:
    if grant.revoked_at is None:
        expires_at = grant.expires_at
        if expires_at is None:
            return False
        if expires_at.tzinfo is None:
            # SQLite is only a test fallback; PostgreSQL stores timestamptz.
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return expires_at > datetime.now(timezone.utc)
    return False


def test_case_wire(value: TestCaseInfo) -> dict:
    result = value.model_dump(mode="json", by_alias=False)
    for key in ("created_at", "updated_at"):
        result[key] = utc_wire_datetime(result[key])
    return result


def canonical_arguments(request: ProviderRequest) -> tuple[dict | list, str]:
    serialized = canonical_bytes(request.arguments)
    canonical = json.loads(serialized)
    return canonical, hashlib.sha256(serialized).hexdigest()


class TestcaseProviderService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _authorize(self, claims: dict, request: ProviderRequest) -> tuple[DomainRunGrant, User, Project]:
        if claims["binding"] != request.binding or request.operation not in claims["ops"]:
            raise permission_denied()
        grant = await self.session.get(DomainRunGrant, claims["jti"])
        if grant is None:
            raise permission_denied(401)
        if not credential_is_active(grant):
            raise permission_denied(401)
        if request.operation not in grant.operations or grant.plugin_id != PLUGIN_ID:
            raise permission_denied()
        expected = (grant.run_id, grant.session_id, grant.domain, grant.project_id, grant.user_id)
        actual = (request.binding.run_id, request.binding.session_id, request.binding.domain, request.binding.project_id, request.binding.user_id)
        if expected != actual:
            raise permission_denied()
        actor = await self.session.get(User, grant.user_id)
        project = await self.session.get(Project, grant.project_id)
        allowed = False
        if actor is not None and actor.is_active and project is not None:
            allowed = await (can_view_project if request.operation == "testcase.case.lookup" else can_edit_project)(self.session, actor, project.id)
        if not allowed:
            raise not_found()  # Do not reveal a resource outside this actor's visibility.
        return grant, actor, project  # type: ignore[return-value]

    async def execute(self, claims: dict, request: ProviderRequest) -> tuple[str, dict | None]:
        # One transaction spans the claim, business rows and committed snapshot.
        # Any failure rolls back all of them; it never leaves a bogus pending claim.
        try:
            outcome, test_case = await self._execute_in_transaction(claims, request)
            await self.session.commit()
            return outcome, test_case
        except Exception:
            await self.session.rollback()
            raise

    async def _execute_in_transaction(self, claims: dict, request: ProviderRequest) -> tuple[str, dict | None]:
        grant, _actor, project = await self._authorize(claims, request)
        canonical, arguments_hash = canonical_arguments(request)
        inserted = (await self.session.execute(
            select(DomainOperationCall)
            .where(DomainOperationCall.grant_id == grant.id)
            .where(DomainOperationCall.operation == request.operation)
            .where(DomainOperationCall.idempotency_key == request.idempotency_key)
            .with_for_update()
        )).scalar_one_or_none()
        if inserted is not None:
            return self._readback(inserted, canonical, arguments_hash)
        claim = DomainOperationCall(
            grant_id=grant.id, operation=request.operation, idempotency_key=request.idempotency_key,
            request_id=request.request_id, tool_call_id=request.tool_call_id,
            canonical_arguments=canonical, arguments_hash=arguments_hash,
        )
        try:
            self.session.add(claim)
            await self.session.flush()
        except IntegrityError as error:
            # Do not retain a savepoint after rolling back a failed business write.
            # The complete request is rolled back; an uncertain write requires readback.
            raise unavailable() from error
        service = TestCaseService(self.session)
        if request.operation == "testcase.case.lookup":
            parsed = LookupArguments.model_validate(request.arguments)
            identifier = str(parsed.id) if parsed.id is not None else parsed.identifier
            tc = await service.repo.get_in_project(project.id, identifier or "")
            if tc is None:
                raise not_found()
            result = service._to_info(await service.repo.get_by_id_with_relations(tc.id))
        elif request.operation == "testcase.case.create":
            parsed = CreateArguments.model_validate(request.arguments)
            result = await service.create_test_case(project.identifier, None, parsed, grant.user_id)  # type: ignore[arg-type]
        else:
            parsed = UpdateArguments.model_validate(request.arguments)
            result = await service.update_test_case(
                project.identifier, str(parsed.id), parsed.to_service(), grant.user_id, parsed.expected_version,
            )
        wire = test_case_wire(result)
        if UUID(wire["project_id"]) != project.id:
            raise unavailable()
        claim.status = "committed"
        claim.result_test_case = wire
        claim.committed_at = datetime.now(timezone.utc)
        await self.session.flush()
        return "committed", wire

    def _readback(self, claim: DomainOperationCall, canonical: dict | list, arguments_hash: str):
        if canonical != claim.canonical_arguments or arguments_hash != claim.arguments_hash:
            raise conflict()
        if claim.status == "pending" or claim.result_test_case is None:
            return "pending", None
        committed = TestCaseInfo.model_validate(claim.result_test_case)
        return "committed", test_case_wire(committed)


def map_business_error(error: Exception):
    if isinstance(error, (BadRequestException, ValidationError)):
        from deeptutor.testlab_backend.provider.errors import invalid_input
        return invalid_input()
    if isinstance(error, ConflictException):
        return conflict()
    if isinstance(error, NotFoundException):
        return not_found()
    return None
