"""Explicit, separately configured Provider Broker settings."""

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettings(BaseSettings):
    """Default-off. Enabling without a distinct signing key fails closed."""

    model_config = SettingsConfigDict(env_prefix="TESTLAB_DSH_PROVIDER_", extra="ignore")

    enabled: bool = False
    host_enabled: bool = False
    signing_key: SecretStr | None = None
    # Reserved configuration only; pending-call limiting is not implemented.
    max_pending_calls: int = Field(default=128, ge=1, le=100_000)

    @model_validator(mode="after")
    def validate_activation(self) -> "ProviderSettings":
        if (self.enabled or self.host_enabled) and self.signing_key is None:
            raise ValueError("Provider requires an independent signing key")
        if (
            self.signing_key is not None
            and self.signing_key.get_secret_value()
            == "dev-secret-change-me-in-prod-1234567890"
        ):
            raise ValueError("Provider requires an independent signing key")
        if (
            self.signing_key is not None
            and (self.enabled or self.host_enabled)
            and len(self.signing_key.get_secret_value()) < 32
        ):
            raise ValueError("Provider signing key is too short")
        return self

    def require_signing_key(self) -> str:
        if self.signing_key is None:
            raise RuntimeError("Provider is not configured with an independent signing key")
        value = self.signing_key.get_secret_value()
        if len(value) < 32:
            raise RuntimeError("Provider signing key is too short")
        return value
