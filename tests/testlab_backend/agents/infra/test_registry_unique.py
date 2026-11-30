from deeptutor.testlab_backend.agents.infra.tool_registry import get_local_tools


def test_infra_domain_keeps_its_enriched_listing_as_the_only_named_owner():
    tools = get_local_tools()
    names = [tool.name for tool in tools]
    assert len(names) == len(set(names))
    listing = tools[names.index("list_infra_targets")]
    assert listing.coroutine.__module__ == "deeptutor.testlab_backend.agents.infra.tools.registry_tools"
    assert "run_sql_query" in names and "run_ssh_command" in names
