import pytest

from tasks.testing.create_mvp_secret_objects import SECRET_NAMES, create_command


def test_secret_inventory_has_expected_isolated_objects_without_values():
    assert len(SECRET_NAMES) == 19
    assert all(name.startswith("lumi-mvp-") for name in SECRET_NAMES)
    for name in SECRET_NAMES:
        command = create_command(name)
        assert command[1:3] == ["secrets", "create"]
        assert "--replication-policy" in command


def test_secret_inventory_rejects_production_or_arbitrary_names():
    with pytest.raises(ValueError):
        create_command("lumi-production-core-secret")
