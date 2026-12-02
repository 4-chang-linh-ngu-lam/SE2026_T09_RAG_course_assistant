import json

import pytest

from app.maintenance import __main__ as maintenance_cli


def test_testing_fixture_manifest_is_private_atomic_and_non_overwriting(tmp_path, monkeypatch):
    root = tmp_path / "fixtures"
    root.mkdir()
    monkeypatch.setattr(maintenance_cli, "_LOAD_FIXTURE_ROOT", root)
    target = root / "core-manifest.json"
    fixture = {"namespace": "testing-only", "users": [{"password": "synthetic-secret"}]}

    maintenance_cli._write_load_fixture_manifest(target, fixture)

    assert json.loads(target.read_text(encoding="utf-8")) == fixture
    assert not list(root.glob("*.pending"))
    if hasattr(target.stat(), "st_mode") and target.stat().st_mode & 0o777 != 0o600:
        pytest.skip("Windows filesystem does not expose POSIX mode bits")
    with pytest.raises(FileExistsError):
        maintenance_cli._write_load_fixture_manifest(target, fixture)


def test_testing_fixture_manifest_rejects_output_outside_ignored_volume(tmp_path, monkeypatch):
    root = tmp_path / "fixtures"
    root.mkdir()
    monkeypatch.setattr(maintenance_cli, "_LOAD_FIXTURE_ROOT", root)

    with pytest.raises(ValueError, match="protected Testing volume"):
        maintenance_cli._write_load_fixture_manifest(tmp_path / "unsafe.json", {})
