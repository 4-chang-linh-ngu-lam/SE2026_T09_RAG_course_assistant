import asyncio

from document_service.worker_main import _worker_loop


def test_document_worker_once_mode_runs_one_claim_cycle():
    class Worker:
        def __init__(self):
            self.calls = 0

        async def run_once(self):
            self.calls += 1
            return True

    worker = Worker()
    assert asyncio.run(_worker_loop(worker, once=True)) is True
    assert worker.calls == 1
