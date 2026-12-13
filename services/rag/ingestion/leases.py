"""Background lease renewal without holding a database transaction open."""

from __future__ import annotations

import os
import socket
import threading


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class LeaseHeartbeat:
    def __init__(self, heartbeat, *, lease_seconds: int):
        if lease_seconds < 3:
            raise ValueError("lease must be at least three seconds")
        self.heartbeat = heartbeat
        self.interval = max(1, lease_seconds // 3)
        self.stop_event = threading.Event()
        self.thread = None
        self.error = None

    def __enter__(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def _run(self):
        while not self.stop_event.wait(self.interval):
            try:
                self.heartbeat()
            except Exception as error:  # noqa: BLE001 - surface worker failures to caller
                self.error = error
                self.stop_event.set()

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join()
        if self.error is not None and exc_type is None:
            raise self.error
        return False
