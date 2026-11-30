"""Host receipt of native DSH tool-result envelopes, with exact ACK semantics."""

import hashlib

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.test_case import TestCase
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.provider.contracts import PLUGIN_ID, DomainEnvelope, canonical_bytes, utc_wire_datetime
from deeptutor.testlab_backend.provider.models import DomainBridgeCursor, DomainEventReceipt, DomainOperationCall, DomainRunGrant
from deeptutor.testlab_backend.provider.provider_service import credential_is_active
from deeptutor.testlab_backend.security.permissions import can_view_project


class HostEventError(HTTPException):
    def __init__(self, code: str, status_code: int):
        super().__init__(status_code=status_code, detail={"error": {"code": code, "message": "Domain event was not accepted"}})


def host_error(code: str, status: int) -> HostEventError:
    return HostEventError(code, status)


async def grant_for_bridge(session: AsyncSession, claims: dict, envelope: DomainEnvelope, grant: DomainRunGrant) -> None:
    binding = claims["binding"]
    if (binding.run_id, binding.session_id) != (envelope.run_id, envelope.session_id):
        raise host_error("wrong_binding", 403)
    if (grant.run_id, grant.session_id, grant.domain, grant.user_id, grant.project_id) != (envelope.run_id, envelope.session_id, envelope.domain, binding.user_id, binding.project_id):
        raise host_error("wrong_binding", 403)
    # Grant expiration and revocation are checked above.
    actor = await session.get(User, grant.user_id)
    from deeptutor.testlab_backend.models.project import Project
    project = await session.get(Project, grant.project_id)
    if actor is None or not actor.is_active or project is None or not await can_view_project(session, actor, grant.project_id):
        raise host_error("wrong_binding", 403)
    if envelope.data.test_case.project_id != grant.project_id:
        raise host_error("wrong_binding", 403)


async def verify_committed_operation(
    session: AsyncSession, envelope: DomainEnvelope, grant: DomainRunGrant,
) -> None:
    """An event may record, but never invent, an atomic Provider operation."""
    from deeptutor.testlab_backend.provider.provider_service import test_case_wire

    operation = (await session.execute(
        select(DomainOperationCall).where(
            DomainOperationCall.grant_id == grant.id,
            DomainOperationCall.operation == envelope.operation,
            DomainOperationCall.tool_call_id == envelope.tool_call_id,
            DomainOperationCall.status == "committed",
            DomainOperationCall.committed_at.is_not(None),
            DomainOperationCall.result_test_case.is_not(None),
        ).with_for_update()
    )).scalar_one_or_none()
    if (operation is None
            or operation.result_test_case != test_case_wire(envelope.data.test_case)
            or operation.arguments_hash != envelope.argument_digest):
        raise host_error("unreconciled_operation", 409)


async def receive_domain_event(session: AsyncSession, claims: dict, envelope: DomainEnvelope) -> dict:
    # This service owns its atomic boundary; no implicit dependency commit is needed.
    try:
        ack = await _receive_in_transaction(session, claims, envelope)
        await session.commit()
        return ack
    except Exception:
        await session.rollback()
        raise


async def _receive_in_transaction(
    session: AsyncSession, claims: dict, envelope: DomainEnvelope,
) -> dict:
    try:
        grant = await session.get(DomainRunGrant, claims["jti"])
        if grant is None or not credential_is_active(grant):
            raise host_error("permission_denied", 401)
        binding = claims["binding"]
        token_binding = (binding.run_id, binding.session_id, binding.domain, binding.project_id, binding.user_id)
        persisted_binding = (grant.run_id, grant.session_id, grant.domain, grant.project_id, grant.user_id)
        if (grant.plugin_id != PLUGIN_ID or token_binding != persisted_binding
                or envelope.operation not in grant.operations or envelope.operation not in claims["ops"]):
            raise host_error("wrong_binding", 403)
        cursor = await session.get(DomainBridgeCursor, grant.run_id, with_for_update=True)
        if cursor is None:
            raise host_error("wrong_binding", 403)
        await grant_for_bridge(session, claims, envelope, grant)
        payload = envelope.model_dump(mode="json", by_alias=True)
        payload["recordedAt"] = utc_wire_datetime(payload["recordedAt"])
        digest = hashlib.sha256(canonical_bytes(payload)).hexdigest()
        receipt = (await session.execute(
            select(DomainEventReceipt).where(
                DomainEventReceipt.grant_id == grant.id,
                DomainEventReceipt.seq == envelope.seq,
            ).with_for_update()
        )).scalar_one_or_none()
        if receipt is not None:
            if _different_receipt(receipt, envelope, payload, digest):
                raise host_error("duplicate_conflict", 409)
            return _ack(receipt, cursor)
        await verify_committed_operation(session, envelope, grant)
        receipt = DomainEventReceipt(
            grant_id=grant.id, run_id=envelope.run_id, session_id=envelope.session_id,
            domain=envelope.domain, seq=envelope.seq, event_type=envelope.event_type,
            tool_call_id=envelope.tool_call_id, payload_hash=digest, envelope=payload,
        )
        session.add(receipt)
        await session.flush()
        cursor.latest_observed_seq = max(cursor.latest_observed_seq, envelope.seq)
        cursor.ack_seq = max(cursor.ack_seq, envelope.seq)
        # next_offset is advanced only by the persisted native-log drain.
        return _ack(receipt, cursor)
    except IntegrityError as error:
        # Do not erase the exact conflict independently diagnosed by this receiver.
        raise host_error("duplicate_conflict", 409) from error


def _different_receipt(receipt, envelope, payload, digest) -> bool:
    return (receipt.payload_hash != digest
        or receipt.envelope != payload
        or (receipt.event_type, receipt.domain, receipt.session_id, receipt.tool_call_id)
        != (envelope.event_type, envelope.domain, envelope.session_id, envelope.tool_call_id))


def _ack(receipt: DomainEventReceipt, cursor: DomainBridgeCursor) -> dict:
    if receipt.seq > cursor.latest_observed_seq:
        cursor.latest_observed_seq = receipt.seq
    if receipt.seq > cursor.ack_seq:
        cursor.ack_seq = receipt.seq
    return {"protocol": "testlab.domain.v1", "accepted": True, "runId": receipt.run_id, "sessionId": receipt.session_id, "seq": receipt.seq}
