import pytest

from tasks.testing.cloudrun_mvp_switch import PROJECT, commands


def test_off_blocks_ingress_before_pausing_queues_and_on_restores_ingress_last():
    off = commands("off", "asia-southeast1", ["lumi-mvp-notification"])
    on = commands("on", "asia-southeast1", ["lumi-mvp-notification"])
    assert off[0][off[0].index("--ingress") + 1] == "internal"
    assert off[1][3] == "pause"
    assert on[0][3] == "resume"
    assert on[1][on[1].index("--ingress") + 1] == "all"
    assert all(command[command.index("--project") + 1] == PROJECT for command in off + on)


@pytest.mark.parametrize("queues", [[], ["production"], ["lumi-mvp-a", "lumi-mvp-a"]])
def test_rejects_unsafe_queue_names(queues):
    with pytest.raises(ValueError):
        commands("off", "asia-southeast1", queues)
