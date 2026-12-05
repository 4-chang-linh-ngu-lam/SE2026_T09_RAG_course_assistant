import pytest

from tasks.testing.cloudrun_service_profiles import PORTS, ServiceProfile

IMAGE = "asia-southeast1-docker.pkg.dev/example/repo/image@sha256:" + "a" * 64


@pytest.mark.parametrize("service,port", PORTS.items())
def test_backend_profile_is_private_bounded_and_uses_scoped_identity(tmp_path, service, port):
    config = tmp_path / "settings.yaml"
    config.write_text("PLACEHOLDER: value\n", encoding="utf-8")
    command = ServiceProfile(service, IMAGE, "asia-southeast1", config).command()
    assert command[3] == f"lumi-mvp-{service}"
    assert "--no-allow-unauthenticated" in command
    assert command[command.index("--port") + 1] == str(port)
    assert command[command.index("--min-instances") + 1] == "0"
    assert command[command.index("--max-instances") + 1] == "1"
    assert f"lumi-mvp-{service}@pelagic-cat-492008-i2.iam.gserviceaccount.com" in command
    assert f"lumi-mvp-{service}-database-url:latest" in " ".join(command)
    assert f"lumi-mvp-{service}-service-jwt-key:latest" in " ".join(command)
    assert ("--use-http2" in command) is (service == "document")


def test_profile_rejects_mutable_images_and_missing_configuration(tmp_path):
    with pytest.raises(ValueError, match="immutable"):
        ServiceProfile("core", "image:latest", "asia-southeast1", tmp_path / "x").command()
    with pytest.raises(ValueError, match="configuration"):
        ServiceProfile("core", IMAGE, "asia-southeast1", tmp_path / "x").command()
