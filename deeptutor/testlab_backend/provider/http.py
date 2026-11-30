"""HTTP adapters; both protocol surfaces are independently default-off."""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.provider.contracts import (
    BRIDGE_AUDIENCE,
    PROVIDER_AUDIENCE,
    PROVIDER_PROTOCOL,
    DomainEnvelope,
    ProviderRequest,
    canonical_bytes,
)
from deeptutor.testlab_backend.provider.errors import DomainProtocolError, invalid_input, permission_denied
from deeptutor.testlab_backend.provider.grants import decode_registered_grant
from deeptutor.testlab_backend.provider.host import HostEventError, host_error, receive_domain_event
from deeptutor.testlab_backend.provider.provider_service import TestcaseProviderService, map_business_error


def bearer_token(request: Request) -> str:
    """A separate run grant is never the product JWT or X-Internal-Token."""
    scheme, separator, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not separator or not 16 <= len(token) <= 4096:
        raise permission_denied(401)
    return token


def request_claims(request: Request, *, audience: str) -> dict:
    signing_key = request.app.state.provider_signing_key.get_secret_value()
    return decode_registered_grant(
        bearer_token(request), audience=audience, secret_key=signing_key,
    )


async def json_body(request: Request, maximum: int) -> dict:
    if not request.headers.get("Content-Type", "").partition(";")[0].strip().lower() == "application/json":
        raise invalid_input()
    length = request.headers.get("Content-Length")
    if length is not None and (not length.isdigit() or int(length) > maximum):
        raise invalid_input()
    try:
        body = await request.body()
        value = json.loads(body)
    except (ValueError, UnicodeError, ClientDisconnect) as error:
        raise invalid_input() from error
    if len(body) > maximum or not isinstance(value, dict) or len(canonical_bytes(value)) > maximum:
        raise invalid_input()
    return value


def protocol_exception(_request: Request, error: DomainProtocolError | HostEventError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.detail)


provider_router = APIRouter()
host_router = APIRouter()


@provider_router.post("/v1/domains/testcase/operations")
async def testcase_operation(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)],
):
    claims = request_claims(request, audience=PROVIDER_AUDIENCE)
    payload = await json_body(request, 300_000)
    try:
        parsed = ProviderRequest.model_validate(payload)
        outcome, test_case = await TestcaseProviderService(db).execute(claims, parsed)
    except (ValidationError, ValueError) as error:
        await db.rollback()
        raise invalid_input() from error
    except Exception as error:
        await db.rollback()
        mapped = map_business_error(error)
        if mapped is not None:
            raise mapped from error
        raise
    response = {
        "protocol": PROVIDER_PROTOCOL,
        "requestId": str(parsed.request_id),
        "outcome": outcome,
    }
    if outcome == "committed":
        response["testCase"] = test_case
    else:
        response.update({
            "operation": parsed.operation,
            "idempotencyKey": str(parsed.idempotency_key),
        })
    return response


@host_router.post("/v1/domain-events")
async def testcase_domain_event(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)],
):
    claims = request_claims(request, audience=BRIDGE_AUDIENCE)
    payload = await json_body(request, 1_048_576)
    try:
        envelope = DomainEnvelope.model_validate(payload)
    except (ValidationError, ValueError) as error:
        await db.rollback()
        raise host_error("schema_invalid", 400) from error
    try:
        ack = await receive_domain_event(db, claims, envelope)
    except Exception:
        await db.rollback()
        raise
    return ack


def create_provider_app(settings) -> FastAPI:
    """Create only enabled surfaces. Nothing is mounted by importing this module."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    configure_provider_app(app, settings)
    return app


def configure_provider_app(app: FastAPI, settings) -> None:
    app.add_exception_handler(DomainProtocolError, protocol_exception)
    app.add_exception_handler(HostEventError, protocol_exception)
    if settings.enabled or settings.host_enabled:
        app.state.provider_signing_key = settings.signing_key
    if settings.enabled:
        app.include_router(provider_router)
    if settings.host_enabled:
        app.include_router(host_router)
