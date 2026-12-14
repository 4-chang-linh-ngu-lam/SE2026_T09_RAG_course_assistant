import pytest

from tasks.testing.cloudrun_migration_jobs import SERVICES, MigrationJob

IMAGE = "asia-southeast1-docker.pkg.dev/example/repo/image@sha256:" + "a" * 64


@pytest.mark.parametrize("service", SERVICES)
def test_migration_job_is_bounded_and_uses_dedicated_identity_and_secret(service):
    command = MigrationJob(service, IMAGE).command("asia-southeast1")
    assert command[:4] == ["gcloud", "run", "jobs", "deploy"]
    assert command[4] == f"lumi-mvp-{service}-migration"
    assert "--args=-m,alembic,upgrade,head" in command
    assert "lumi-mvp-migration@lumi-mvp-se2026-20261205.iam.gserviceaccount.com" in command
    migration_secret = (
        "lumi-mvp-learning-v2-migration-database-url"
        if service == "learning"
        else f"lumi-mvp-{service}-migration-database-url"
    )
    assert migration_secret + ":latest" in " ".join(command)
    assert command[command.index("--max-retries") + 1] == "0"
    assert command[command.index("--tasks") + 1] == "1"


@pytest.mark.parametrize("image", ["image:latest", IMAGE.replace("sha256:", "sha256:bad")])
def test_mutable_or_invalid_images_are_rejected(image):
    with pytest.raises(ValueError, match="immutable"):
        MigrationJob("core", image).command("asia-southeast1")


def test_invalid_region_and_service_are_rejected():
    with pytest.raises(ValueError):
        MigrationJob("production", IMAGE).command("asia-southeast1")
    with pytest.raises(ValueError):
        MigrationJob("core", IMAGE).command("wrong")
