import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from psycopg.errors import (
    ConnectionTimeout,
    InternalError,
    OperationalError,
    UndefinedTable,
)
from psycopg_pool.errors import PoolTimeout, TooManyRequests
# type: ignore  MC8yOmFIVnBZMlhsa0pYb2phTTZWM1o2YVE9PTpkMDQ0MDY1MQ==

P = ParamSpec("P")
T = TypeVar("T")


class RetryableException(Exception):
    pass


RETRIABLE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    OperationalError,
    InternalError,
    RetryableException,
)

OVERLOADED_EXCEPTIONS: tuple[type[BaseException], ...] = (
    PoolTimeout,
    ConnectionTimeout,
    TooManyRequests,
)
# fmt: off  MS8yOmFIVnBZMlhsa0pYb2phTTZWM1o2YVE9PTpkMDQ0MDY1MQ==


def retry_db(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    attempts = 3

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        for i in range(attempts):
            if i == attempts - 1:
                return await func(*args, **kwargs)
            try:
                return await func(*args, **kwargs)
            except UndefinedTable:
                await asyncio.sleep(5)
            except RETRIABLE_EXCEPTIONS:
                await asyncio.sleep(0.01)

    return wrapper
