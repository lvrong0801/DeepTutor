"""Turn a chat model selection into the dsh runtime override.

The browser only ever learns ``profile_id``/``model_id`` (the catalog API is
redacted), so the gateway URL and the credential are resolved here, server-side.
The resulting triple matches what ``dsh_assets.build_runtime_files`` already
accepts as ``model_override``: the model id, the base URL and the API key that
the dsh child process reads through ``TESTLAB_LLM_API_KEY``.

Explicit ``llm_model``/``llm_api_base``/``llm_api_key`` still win so internal
callers that carry credentials keep working; a partial explicit triple is
ignored, exactly like the previous behaviour.
"""
from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)

OVERRIDE_KEYS = ("llm_model", "llm_api_base", "llm_api_key")
SELECTION_KEYS = ("llm_profile_id", "llm_model_id")


def _explicit_override(merged: Mapping[str, Any]) -> dict[str, str]:
    explicit = {
        key: str(merged[key]).strip()
        for key in OVERRIDE_KEYS
        if merged.get(key)
    }
    return explicit if len(explicit) == len(OVERRIDE_KEYS) else {}


def resolve_model_selection_override(merged: Mapping[str, Any]) -> dict[str, str]:
    """Return the dsh override for the model the user picked in the composer.

    Returns an empty dict when the run carries no selection, which keeps the
    platform default. A selection that cannot be resolved to a complete gateway
    plus credential raises instead of silently falling back: quietly answering
    with a different model than the one shown in the picker is worse than a
    visible failure.
    """
    explicit = _explicit_override(merged)
    if explicit:
        return explicit

    profile_id = str(merged.get("llm_profile_id") or "").strip()
    model_id = str(merged.get("llm_model_id") or "").strip()
    if not profile_id or not model_id:
        return {}

    # Imported lazily: the model-selection package pulls the provider registry,
    # which is heavy and not needed for runs that keep the platform default.
    from deeptutor.services.model_selection.llm import LLMSelection
    from deeptutor.services.model_selection.runtime import resolve_llm_config_for_selection

    selection = LLMSelection.from_payload(
        {"profile_id": profile_id, "model_id": model_id}
    )
    if selection is None:  # defensive: both ids were checked as non-empty
        return {}

    try:
        config = resolve_llm_config_for_selection(selection)
    except Exception as error:  # noqa: BLE001 — surface the catalog failure
        raise RuntimeError(
            f"所选模型无法解析（profile={profile_id}, model={model_id}）："
            f"{type(error).__name__}: {error}"
        ) from error

    override = {
        "llm_model": str(config.model or "").strip(),
        "llm_api_base": str(config.base_url or "").strip(),
        "llm_api_key": str(config.api_key or "").strip(),
    }
    missing = [key for key, value in override.items() if not value]
    if missing:
        raise RuntimeError(
            "所选模型缺少运行时参数："
            f"{', '.join(missing)}（profile={profile_id}, model={model_id}）；"
            "请在管理工作区补全该模型的网关地址与密钥"
        )
    logger.info(
        "对话模型覆盖已解析: model=%s base=%s", override["llm_model"], override["llm_api_base"]
    )
    return override


__all__ = ["OVERRIDE_KEYS", "SELECTION_KEYS", "resolve_model_selection_override"]
