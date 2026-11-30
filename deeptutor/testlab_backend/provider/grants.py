"""Durable grant registration and revocation; the Host owns signing material."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from jose import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.provider.contracts import OPERATIONS, PLUGIN_ID, RuntimeBinding
from deeptutor.testlab_backend.provider.errors import conflict, permission_denied
from deeptutor.testlab_backend.provider.models import DomainBridgeCursor, DomainRunGrant
from deeptutor.testlab_backend.security.permissions import can_edit_project


def claims_binding(claims: dict) -> RuntimeBinding:
    return RuntimeBinding.model_validate({
        "protocol": "testlab.runtime.v1", "domain": claims["dom"],
        "runId": claims["run"], "sessionId": claims["sid"],
        "projectId": claims["pid"], "userId": claims["uid"],
    })


def issue_registered_grant(
    grant: DomainRunGrant, *, operation: str | None = None,
    audience: str, lifetime_seconds: int = 300, secret_key: str,
) -> tuple[str, int]:
    if len(secret_key) < 32 or grant.revoked_at is not None or not 1 <= lifetime_seconds <= 900:
        raise ValueError("invalid grant broker configuration")
    if grant.expires_at <= datetime.now(timezone.utc):
        raise ValueError("registered grant expired")
    now = datetime.now(timezone.utc)
    expires_at = min(grant.expires_at, now + timedelta(seconds=lifetime_seconds))
    operations = list(grant.operations) if operation is None else [operation]
    if not 1 <= lifetime_seconds <= 900 or not operations or not set(operations).issubset(set(grant.operations)):
        raise ValueError("grant does not permit the operation")
    claims = {
        "jti": grant.id.hex, "typ": "testlab-run-grant/v1", "aud": audience,
        "run": grant.run_id, "sid": grant.session_id, "dom": grant.domain,
        "plugin": grant.plugin_id, "pid": str(grant.project_id), "uid": str(grant.user_id),
        "sub": str(grant.user_id), "ops": operations, "iat": now, "exp": expires_at,
    }
    return jwt.encode(claims, secret_key, algorithm="HS256"), int(expires_at.timestamp() * 1000)


def decode_registered_grant(token: str, *, audience: str, secret_key: str) -> dict:
    from deeptutor.testlab_backend.provider.errors import permission_denied as denied
    if len(secret_key) < 32:
        raise denied(401)
    try:
        claims = jwt.decode(token, secret_key, algorithms=["HS256"], audience=audience)
        binding = claims_binding(claims)
        jti = UUID(claims["jti"])
        operations = claims["ops"]
        if claims.get("typ") != "testlab-run-grant/v1" or claims.get("plugin") != PLUGIN_ID:
            raise ValueError("wrong grant type")
        if not isinstance(operations, list) or not 1 <= len(operations) <= len(OPERATIONS) or len(set(operations)) != len(operations) or not set(operations).issubset(OPERATIONS):
            raise ValueError("invalid allowlist")
        datetime.fromtimestamp(claims["exp"], tz=timezone.utc)
    except Exception as error:
        raise denied(401) from error
    return {**claims, "jti": jti, "binding": binding, "ops": operations}


async def provision_run_grant(
    session: AsyncSession, binding: RuntimeBinding, *, operations: list[str] | None = None,
    lifetime_seconds: int = 300, secret_key: str,
) -> DomainRunGrant:
    """Register a grant only after a product-authenticated caller supplies the binding.

    ``secret_key`` must come from server-side configuration and is never returned
    or stored in a Session/tool argument. Activate this only behind the Host flag.
    """
    allowed = list(OPERATIONS) if operations is None else operations
    if not allowed or len(set(allowed)) != len(allowed) or not set(allowed).issubset(OPERATIONS) or not 1 <= lifetime_seconds <= 900 or len(secret_key) < 32:
        raise ValueError("invalid grant provisioning constraints")
    actor = await session.get(User, binding.user_id)
    if actor is None or not actor.is_active or not await can_edit_project(session, actor, binding.project_id):
        raise permission_denied()
    existing = (await session.execute(select(DomainRunGrant).where(DomainRunGrant.run_id == binding.run_id).with_for_update())).scalar_one_or_none()
    if existing is not None:
        if (existing.session_id, existing.project_id, existing.user_id, existing.domain, existing.plugin_id) != (binding.session_id, binding.project_id, binding.user_id, binding.domain, PLUGIN_ID):
            raise conflict()
        return existing
    now = datetime.now(timezone.utc)
    grant = DomainRunGrant(
        id=uuid4(), **binding.model_dump(include={"run_id", "session_id", "domain", "project_id", "user_id"}, by_alias=False),
        plugin_id=PLUGIN_ID, operations=allowed, issued_at=now,
        expires_at=now + timedelta(seconds=lifetime_seconds),
    )
    session.add(grant)
    session.add(DomainBridgeCursor(run_id=binding.run_id))
    await session.flush()
    return grant


async def revoke_run_grant(session: AsyncSession, run_id: str) -> bool:
    grant = (await session.execute(select(DomainRunGrant).where(DomainRunGrant.run_id == run_id).with_for_update())).scalar_one_or_none()
    if grant is None:
        return False
    if grant.revoked_at is None:
        grant.revoked_at = datetime.now(timezone.utc)
        await session.flush()
    return True
