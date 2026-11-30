from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    BaseUser,
)
from starlette.authentication import (
    UnauthenticatedUser as StarletteUnauthenticatedUser,
)
from starlette.requests import HTTPConnection
# noqa  MC8yOmFIVnBZMlhsa0pYb2phTTZNbWN3Unc9PTo0ODdlZmZmZQ==


class UnauthenticatedUser(StarletteUnauthenticatedUser):
    @property
    def identity(self) -> str:
        return ""
# noqa  MS8yOmFIVnBZMlhsa0pYb2phTTZNbWN3Unc9PTo0ODdlZmZmZQ==


class NoopAuthBackend(AuthenticationBackend):
    async def authenticate(
        self, conn: HTTPConnection
    ) -> tuple[AuthCredentials, BaseUser] | None:
        return AuthCredentials(), UnauthenticatedUser()
