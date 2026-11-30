"""Compatibility imports for the durable Host-grant protocol.

Signing, registration, expiration and revocation have one implementation in
``grants``. This module never falls back to the product login JWT key.
"""

from deeptutor.testlab_backend.provider.grants import (
    decode_registered_grant,
    issue_registered_grant,
    provision_run_grant,
    revoke_run_grant,
)

__all__ = [
    "decode_registered_grant",
    "issue_registered_grant",
    "provision_run_grant",
    "revoke_run_grant",
]
