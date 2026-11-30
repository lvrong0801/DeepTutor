"""infra_agent 工具注册表"""

from typing import List

from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools
from deeptutor.testlab_backend.agents.infra.tools import (
    create_infra_target,
    delete_infra_target,
    list_infra_targets,
    test_infra_target,
    update_infra_target,
)


def get_local_tools() -> List[BaseTool]:
    """本地工具:目标登记/维护 + 共享基础设施工具(查 SQL/SSH)"""
    return [
        list_infra_targets,
        create_infra_target,
        update_infra_target,
        delete_infra_target,
        test_infra_target,
        # Keep this domain's richer listing (identifier/project linkage) as the
        # sole owner of the public name; shared SQL/SSH tools remain inherited.
        *(tool for tool in get_infra_tools() if tool.name != "list_infra_targets"),
    ]


