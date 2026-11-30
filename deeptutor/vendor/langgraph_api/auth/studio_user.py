from langgraph_sdk.auth.types import StudioUser as StudioUserBase
from starlette.authentication import BaseUser

# noqa  MC8yOmFIVnBZMlhsa0pYb2phTTZjSGRuTlE9PTo5NGExZjBmOA==

class StudioUser(StudioUserBase, BaseUser):
    """StudioUser class."""

    def dict(self):
        return {
            "kind": "StudioUser",
            "is_authenticated": self.is_authenticated,
            "display_name": self.display_name,
            "identity": self.identity,
            "permissions": self.permissions,
        }
# type: ignore  MS8yOmFIVnBZMlhsa0pYb2phTTZjSGRuTlE9PTo5NGExZjBmOA==
