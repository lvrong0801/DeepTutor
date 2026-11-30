"""Structured domain inputs are candidates, not other domains' grants."""
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _run_context


def test_domain_inputs_remain_scoped_to_their_agent():
    fields = {
        "scenario_id": "scene-1", "device_id": "emulator-5554",
        "app_package": "com.example.app", "apk_path": "workspace/test.apk",
        "dataset_id": "dataset-1", "llm_env_profile_id": "profile-1",
        "graph_id": "agent-1", "model_id": "GLM-5.3", "pentest_id": "pentest-1",
        "infra_target_id": "infra-1", "target_id": "target-1", "schedule_id": "schedule-1",
        "dataset_name": "staging", "target_module": "web_agent",
        "user_id": "untrusted-client", "langgraph_auth_user_id": "authenticated-user",
    }
    expected = {
        "android_agent": ("scenario_id", "device_id", "app_package", "apk_path"),
        "perf_agent": ("scenario_id", "dataset_id", "llm_env_profile_id", "graph_id", "model_id"),
        "security_agent": ("pentest_id",),
        "infra_agent": ("infra_target_id", "target_id"),
        "scheduler_agent": ("schedule_id", "dataset_name", "device_id", "target_id", "target_module"),
    }
    for slug, names in expected.items():
        context, _ = _run_context({"configurable": fields}, slug)
        assert context["user_id"] == "authenticated-user"
        assert all(context.get(name) == fields[name] for name in names)
        for forbidden in set(fields) - set(names) - {"user_id", "langgraph_auth_user_id"}:
            assert forbidden not in context
        assert "api_execution_candidate" not in context
    for slug in ("testcase_generator_agent", "web_agent"):
        context, _ = _run_context({"configurable": fields}, slug)
        for forbidden in set(fields) - {"user_id", "langgraph_auth_user_id"}:
            assert forbidden not in context
