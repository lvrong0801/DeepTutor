"""The composer's model picker only sends ids; the gateway and key resolve here."""
import pytest

from deeptutor.testlab_backend.agents.web_mcp import llm_override


def test_no_selection_keeps_the_platform_default():
    assert llm_override.resolve_model_selection_override({}) == {}
    assert llm_override.resolve_model_selection_override(
        {"project_identifier": "PR-1", "enable_rag": "true"}
    ) == {}


def test_partial_explicit_triple_is_ignored_like_before():
    """A half-filled explicit override must not be half-applied."""
    assert llm_override.resolve_model_selection_override({"llm_model": "kimi-k3"}) == {}


def test_explicit_triple_wins_over_a_picker_selection():
    merged = {
        "llm_model": "internal-model",
        "llm_api_base": "http://internal/v1",
        "llm_api_key": "internal-key",
        "llm_profile_id": "llm-profile-newapi",
        "llm_model_id": "llm-model-kimi-k3",
    }
    assert llm_override.resolve_model_selection_override(merged) == {
        "llm_model": "internal-model",
        "llm_api_base": "http://internal/v1",
        "llm_api_key": "internal-key",
    }


def test_profile_and_model_ids_resolve_into_a_complete_override(monkeypatch):
    class _Config:
        model = "kimi-k3.1"
        base_url = "http://10.99.134.35:50200/v1"
        api_key = "sk-resolved"

    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.resolve_llm_config_for_selection",
        lambda selection: _Config(),
    )

    override = llm_override.resolve_model_selection_override({
        "llm_profile_id": "llm-profile-other",
        "llm_model_id": "llm-model-other",
    })

    assert override == {
        "llm_model": "kimi-k3.1",
        "llm_api_base": "http://10.99.134.35:50200/v1",
        "llm_api_key": "sk-resolved",
    }


def test_incomplete_gateway_fails_loudly_instead_of_using_another_model(monkeypatch):
    class _Config:
        model = "kimi-k3.1"
        base_url = ""
        api_key = "sk-resolved"

    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.resolve_llm_config_for_selection",
        lambda selection: _Config(),
    )

    with pytest.raises(RuntimeError, match="缺少运行时参数"):
        llm_override.resolve_model_selection_override({
            "llm_profile_id": "p", "llm_model_id": "m",
        })


def test_unknown_selection_reports_the_catalog_failure(monkeypatch):
    def _boom(selection):
        raise KeyError("unknown model")

    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.resolve_llm_config_for_selection",
        _boom,
    )

    with pytest.raises(RuntimeError, match="所选模型无法解析"):
        llm_override.resolve_model_selection_override({
            "llm_profile_id": "ghost", "llm_model_id": "ghost",
        })


def test_run_context_uses_the_picker_selection(monkeypatch):
    """Both drivers read the selection through _run_context."""
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph

    class _Config:
        model = "deepseek-v4.1-flash"
        base_url = "http://10.99.134.35:50200/v1"
        api_key = "sk-resolved"

    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.resolve_llm_config_for_selection",
        lambda selection: _Config(),
    )

    _context, override = dsh_driver_graph._run_context({
        "configurable": {
            "project_identifier": "PR-1",
            "llm_profile_id": "llm-profile-3",
            "llm_model_id": "llm-model-3",
        }
    })

    assert override["llm_model"] == "deepseek-v4.1-flash"
    assert override["llm_api_base"].endswith("/v1")
