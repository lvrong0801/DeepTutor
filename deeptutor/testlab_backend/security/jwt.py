from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import Request
from jose import JWTError, jwt

from deeptutor.testlab_backend.config.settings import settings


def create_access_token(user_id: UUID, email: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            audience=settings.jwt_audience,
        )
    except JWTError:
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="无效或过期的凭据")


def get_token_from_request(request: Request) -> str:
    authorization = request.headers.get("Authorization")
    if authorization:
        try:
            scheme, token = authorization.split()
            if scheme.lower() == "bearer":
                return token
        except (ValueError, AttributeError):
            pass

    token = request.cookies.get("access_token")
    if token:
        return token

    from fastapi import HTTPException
    raise HTTPException(status_code=401, detail="缺少认证信息")
