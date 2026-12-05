import pytest

from tasks.testing.cloudrun_storage_buckets import (
    BUCKETS,
    PROJECT,
    REGION,
    create_command,
)


@pytest.mark.parametrize("bucket", BUCKETS)
def test_storage_buckets_are_regional_private_and_uniform_access(bucket):
    command = create_command(bucket)

    assert command[4] == f"gs://{bucket}"
    assert command[command.index("--project") + 1] == PROJECT
    assert command[command.index("--location") + 1] == REGION
    assert "--uniform-bucket-level-access" in command
    assert "--public-access-prevention" in command


def test_storage_bucket_creator_rejects_non_mvp_bucket():
    with pytest.raises(ValueError):
        create_command("production-private-data")
