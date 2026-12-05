
import pytest

from tasks.testing.upload_mvp_signing_secrets import add_version_command, secret_files


def test_signing_version_plan_uses_only_mvp_secret_names_and_file_paths(tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name in ("core", "document", "learning", "notification", "ai"):
        (secrets / f"{name}.key").write_text("PRIVATE MATERIAL", encoding="ascii")
    (secrets / "core-user-jwt.secret").write_text("USER SECRET", encoding="ascii")
    files = secret_files(tmp_path)
    assert len(files) == 6
    for name, path in files:
        command = add_version_command(name, path)
        assert "--data-file" in command
        assert "PRIVATE MATERIAL" not in " ".join(command)
        assert name.startswith("lumi-mvp-")


def test_signing_version_plan_fails_on_missing_or_symlinked_payload(tmp_path):
    (tmp_path / "secrets").mkdir()
    with pytest.raises(ValueError, match="unavailable"):
        secret_files(tmp_path)
