"""scheduler agent 本地工具装配"""

from deeptutor.testlab_backend.agents.scheduler.tools import (
    create_scheduled_task,
    delete_scheduled_task,
    list_scheduled_tasks,
    list_task_runs,
    list_targets,
    run_task_now,
    toggle_scheduled_task,
    update_scheduled_task,
)


from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools


def get_local_tools():
    return get_infra_tools() + [
        list_scheduled_tasks,
        list_targets,
        create_scheduled_task,
        update_scheduled_task,
        toggle_scheduled_task,
        run_task_now,
        delete_scheduled_task,
        list_task_runs,
    ]
