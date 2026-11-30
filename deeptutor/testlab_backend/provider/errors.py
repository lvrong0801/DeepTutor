"""Provider errors expose only bounded protocol codes and generic messages."""

from typing import Literal

from fastapi import HTTPException


ErrorCode = Literal[
    "invalid_input", "permission_denied", "approval_required", "not_found",
    "conflict", "unavailable", "timeout", "cancelled", "internal",
]


class DomainProtocolError(HTTPException):
    def __init__(self, code: ErrorCode, status_code: int):
        super().__init__(status_code=status_code, detail={"error": {"code": code, "message": "Domain operation was not accepted"}})


def invalid_input() -> DomainProtocolError:
    return DomainProtocolError("invalid_input", 400)


def permission_denied(status_code: int = 403) -> DomainProtocolError:
    return DomainProtocolError("permission_denied", status_code)


def not_found() -> DomainProtocolError:
    return DomainProtocolError("not_found", 404)


def conflict() -> DomainProtocolError:
    return DomainProtocolError("conflict", 409)


def unavailable() -> DomainProtocolError:
    return DomainProtocolError("unavailable", 503)
