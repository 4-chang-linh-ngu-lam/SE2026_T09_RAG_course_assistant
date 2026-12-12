import pytest

from tasks.testing.cloudrun_clamav_job import command

IMAGE = "asia-southeast1-docker.pkg.dev/project/repo/document@sha256:" + "a" * 64


def test_clamav_refresh_job_is_bounded_and_uses_its_own_service_account(tmp_path):
    env = tmp_path / "clamav.yaml"
    env.write_text(
        "DOCUMENT_CLOUD_RUN_IAM_AUTH_ENABLED: 'true'\n"
        "DOCUMENT_STORAGE_BACKEND: gcs\n"
        "DOCUMENT_MALWARE_SIGNATURES_BUCKET: lumi-mvp-clamav-signatures\n",
        encoding="utf-8",
    )
    args = command(IMAGE, "asia-southeast1", env)
    assert args[4] == "lumi-mvp-clamav-refresh"
    assert "lumi-mvp-clamav-refresh@lumi-mvp-se2026-20261205.iam.gserviceaccount.com" in args
    assert "--max-retries" in args and args[args.index("--max-retries") + 1] == "0"
    assert args[args.index("--tasks") + 1] == "1"
    assert any(
        value.startswith("--args=") and "document_service.refresh_clamav_signatures" in value
        for value in args
    )


def test_clamav_refresh_rejects_mutable_images(tmp_path):
    env = tmp_path / "clamav.yaml"
    env.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="immutable"):
        command("document:latest", "asia-southeast1", env)
