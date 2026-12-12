import asyncio
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import ParamSpec, TypeVar

from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.common.errors import AppError
from app.common.logging import logger

P = ParamSpec("P")
T = TypeVar("T")


@asynccontextmanager
async def operation_heartbeat(
    stale_seconds: float, refresh: Callable[[], bool]
) -> AsyncIterator[None]:
    async def pulse() -> None:
        while True:
            await asyncio.sleep(stale_seconds / 3)
            try:
                if not await run_in_threadpool(refresh):
                    return
            except SQLAlchemyError:
                logger.warning("dependency_unready")

    task = asyncio.create_task(pulse())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class RagExecutor:
    def __init__(
        self,
        workers: int,
        admission_seconds: float,
        thread_name_prefix: str = "ai-rag",
    ):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=thread_name_prefix)
        self._capacity = asyncio.BoundedSemaphore(workers)
        self._admission_seconds = admission_seconds

    async def run(self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        try:
            await asyncio.wait_for(self._capacity.acquire(), self._admission_seconds)
        except TimeoutError:
            raise AppError(503) from None
        try:
            work = asyncio.get_running_loop().run_in_executor(
                self._pool, partial(function, *args, **kwargs)
            )
        except BaseException:
            self._capacity.release()
            raise

        def release_when_done(result: asyncio.Future) -> None:
            self._capacity.release()
            if not result.cancelled():
                # Consume a detached worker's exception if the caller disconnected.
                result.exception()

        work.add_done_callback(release_when_done)
        return await asyncio.shield(work)

    async def close(self) -> None:
        await asyncio.to_thread(self._pool.shutdown, wait=True, cancel_futures=True)
