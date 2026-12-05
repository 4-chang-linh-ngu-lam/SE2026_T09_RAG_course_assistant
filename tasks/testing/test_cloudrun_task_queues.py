import pytest

from tasks.testing.cloudrun_migration_jobs import SERVICES
from tasks.testing.cloudrun_task_queues import queue_command


@pytest.mark.parametrize("service", SERVICES)
def test_task_queue_has_mvp_identity_and_bounded_dispatch(service):
    command = queue_command("create", service, "asia-southeast1")
    assert command[4] == f"lumi-mvp-{service}-tasks"
    assert command[command.index("--max-concurrent-dispatches") + 1] == "1"
    assert command[command.index("--max-attempts") + 1] == "3"
    assert command[command.index("--max-retry-duration") + 1] == "1800s"
    assert command[command.index("--project") + 1] == "lumi-mvp-se2026-20261205"


def test_task_queue_rejects_non_mvp_targets():
    with pytest.raises(ValueError):
        queue_command("create", "production", "asia-southeast1")
    with pytest.raises(ValueError):
        queue_command("update", "core", "wrong")
