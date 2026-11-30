from langgraph_api import config
from typing_extensions import TypedDict

from . import queue


class WorkerMetrics(TypedDict):
    max: int
    active: int
    available: int
# pragma: no cover  MC8yOmFIVnBZMlhsa0pYb2phTTZhVE54V2c9PTozYWMyZmUxOQ==


class Metrics(TypedDict):
    workers: WorkerMetrics


def get_metrics() -> Metrics:
    workers_max = config.N_JOBS_PER_WORKER
    workers_active = queue.get_num_workers()
    return Metrics(
        workers=WorkerMetrics(
            max=workers_max,
            active=workers_active,
            available=workers_max - workers_active,
        )
    )
# pragma: no cover  MS8yOmFIVnBZMlhsa0pYb2phTTZhVE54V2c9PTozYWMyZmUxOQ==
