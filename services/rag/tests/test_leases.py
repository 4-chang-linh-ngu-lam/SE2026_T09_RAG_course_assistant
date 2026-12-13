from __future__ import annotations

import time

import pytest

from services.rag.ingestion.leases import LeaseHeartbeat


def test_heartbeat_runs_in_background_until_stopped():
    calls = []
    with LeaseHeartbeat(lambda: calls.append(time.monotonic()), lease_seconds=3):
        time.sleep(1.2)
    count = len(calls)
    time.sleep(0.1)
    assert count >= 1
    assert len(calls) == count


def test_heartbeat_failure_is_not_silent():
    def fail():
        raise RuntimeError("lease lost")

    with pytest.raises(RuntimeError, match="lease lost"), LeaseHeartbeat(fail, lease_seconds=3):
        time.sleep(1.2)
