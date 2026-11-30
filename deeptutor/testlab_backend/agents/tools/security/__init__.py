"""
Security Agent 工具模块

本目录包含所有渗透测试智能体的工具定义，按功能分类组织：
- 信息收集 (recon)
- 漏洞利用 (exploit)
- 报告生成 (report)
- 结果存储 (storage)
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from typing import List
from langchain_core.tools import BaseTool
# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZaVEJDVFE9PTplMDgyMWIyZQ==

from deeptutor.testlab_backend.agents.tools.security.recon_tools import (
    recon_subdomains,
    recon_port_scan,
    recon_directory_scan,
    recon_fingerprint,
    recon_full_scan,
)

from deeptutor.testlab_backend.agents.tools.security.exploit_tools import (
    exploit_sqli,
    exploit_xss,
    exploit_lfi,
    exploit_file_download,
    exploit_full_scan,
)

from deeptutor.testlab_backend.agents.tools.security.report_tools import (
    generate_pentest_report,
    generate_executive_summary,
    generate_html_pentest_report,
)
# pragma: no cover  MS80OmFIVnBZMlhsa0pYb2phTTZaVEJDVFE9PTplMDgyMWIyZQ==

from deeptutor.testlab_backend.agents.tools.security.storage_tools import (
    storage_create_project,
    storage_list_projects,
    storage_add_vulnerability,
    storage_list_vulnerabilities,
    storage_update_vulnerability_status,
    storage_save_scan_result,
    storage_get_scan_results,
    storage_save_report,
    storage_get_statistics,
)

from deeptutor.testlab_backend.agents.tools.security.pentest_mgmt_tools import (
    mgmt_create_pentest,
    mgmt_list_pentests,
    mgmt_save_pentest_report,
    mgmt_list_reports,
    mgmt_add_vulnerability,
    mgmt_list_vulnerabilities,
    mgmt_update_pentest_status,
)

# 按业务域分类的工具列表
RECON_TOOLS = [
    recon_subdomains,
    recon_port_scan,
    recon_directory_scan,
    recon_fingerprint,
    recon_full_scan,
]

EXPLOIT_TOOLS = [
    exploit_sqli,
    exploit_xss,
    exploit_lfi,
    exploit_file_download,
    exploit_full_scan,
]

REPORT_TOOLS = [
    generate_pentest_report,
    generate_executive_summary,
    generate_html_pentest_report,
]
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZaVEJDVFE9PTplMDgyMWIyZQ==

STORAGE_TOOLS = [
    storage_create_project,
    storage_list_projects,
    storage_add_vulnerability,
    storage_list_vulnerabilities,
    storage_update_vulnerability_status,
    storage_save_scan_result,
    storage_get_scan_results,
    storage_save_report,
    storage_get_statistics,
]

MGMT_TOOLS = [
    mgmt_create_pentest,
    mgmt_list_pentests,
    mgmt_save_pentest_report,
    mgmt_list_reports,
    mgmt_add_vulnerability,
    mgmt_list_vulnerabilities,
    mgmt_update_pentest_status,
]

ALL_SECURITY_TOOLS = (
    RECON_TOOLS
    + EXPLOIT_TOOLS
    + REPORT_TOOLS
    + STORAGE_TOOLS
    + MGMT_TOOLS
)


def get_local_tools() -> List[BaseTool]:
    """
    获取所有 Security 本地工具列表。

    MCP 工具（如 Chart MCP Server）在 agent.py 中异步加载，此处只返回本地工具。
    """
    from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools

    return get_infra_tools() + list(ALL_SECURITY_TOOLS)
# noqa  My80OmFIVnBZMlhsa0pYb2phTTZaVEJDVFE9PTplMDgyMWIyZQ==


__all__ = [
    # 信息收集
    "recon_subdomains",
    "recon_port_scan",
    "recon_directory_scan",
    "recon_fingerprint",
    "recon_full_scan",
    # 漏洞利用
    "exploit_sqli",
    "exploit_xss",
    "exploit_lfi",
    "exploit_file_download",
    "exploit_full_scan",
    # 报告生成
    "generate_pentest_report",
    "generate_executive_summary",
    "generate_html_pentest_report",
    # 结果存储
    "storage_create_project",
    "storage_list_projects",
    "storage_add_vulnerability",
    "storage_list_vulnerabilities",
    "storage_update_vulnerability_status",
    "storage_save_scan_result",
    "storage_get_scan_results",
    "storage_save_report",
    "storage_get_statistics",
    # 管理接口
    "mgmt_create_pentest",
    "mgmt_list_pentests",
    "mgmt_save_pentest_report",
    "mgmt_list_reports",
    "mgmt_add_vulnerability",
    "mgmt_list_vulnerabilities",
    "mgmt_update_pentest_status",
    # 分类列表
    "RECON_TOOLS",
    "EXPLOIT_TOOLS",
    "REPORT_TOOLS",
    "STORAGE_TOOLS",
    "MGMT_TOOLS",
    "ALL_SECURITY_TOOLS",
    "get_local_tools",
]
