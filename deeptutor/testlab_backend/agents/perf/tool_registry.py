"""Perf Agent 工具注册表"""

from typing import List

from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.base.dataset_tools import make_dataset_tools
from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import (
    query_perf_scenarios,
    get_perf_scenario_detail,
    create_perf_scenario,
    update_perf_scenario,
    delete_perf_scenarios,
    create_perf_dataset,
    run_perf_scenario,
    get_perf_run_detail,
    cancel_perf_run,
    get_perf_run_trend,
    compare_perf_runs,
    suggest_perf_thresholds,
)


from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools


def get_local_tools() -> List[BaseTool]:
    return get_infra_tools() + [
        query_perf_scenarios,
        get_perf_scenario_detail,
        create_perf_scenario,
        update_perf_scenario,
        delete_perf_scenarios,
        create_perf_dataset,
        run_perf_scenario,
        get_perf_run_detail,
        cancel_perf_run,
        get_perf_run_trend,
        compare_perf_runs,
        suggest_perf_thresholds,
        # 数据集(本模块)
        *make_dataset_tools("perf"),
    ]
