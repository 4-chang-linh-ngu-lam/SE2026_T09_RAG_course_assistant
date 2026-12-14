import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from app.common.upload_security import GcsClamAVSignatureMirror, MalwareScannerUnavailable


class FakeBlob:
    def __init__(self, objects, name):
        self.objects = objects
        self.name = name

    def download_as_bytes(self, *, timeout):
        assert timeout > 0
        return self.objects[self.name]

    def download_to_filename(self, filename, *, timeout):
        assert timeout > 0
        with open(filename, "wb") as stream:
            stream.write(self.objects[self.name])


class FakeBucket:
    def __init__(self, objects):
        self.objects = objects

    def blob(self, name):
        return FakeBlob(self.objects, name)


def _snapshot(snapshot_id="a" * 32, *, corrupt_checksum=False):
    files = {"main.cvd": b"main signature", "daily.cvd": b"daily signature"}
    metadata = [
        {
            "name": name,
            "size": len(data),
            "sha256": ("0" * 64 if corrupt_checksum else hashlib.sha256(data).hexdigest()),
        }
        for name, data in files.items()
    ]
    now = datetime.now(UTC)
    manifest = {
        "format": "lumi-clamav-signatures-v1",
        "snapshot": snapshot_id,
        "created_at": now.isoformat(),
        "source_build_at": (now - timedelta(minutes=1)).isoformat(),
        "files": metadata,
    }
    objects = {
        "clamav/signatures/active.json": json.dumps({"snapshot": snapshot_id}).encode(),
        f"clamav/signatures/snapshots/{snapshot_id}/manifest.json": json.dumps(manifest).encode(),
        **{
            f"clamav/signatures/snapshots/{snapshot_id}/{name}": data
            for name, data in files.items()
        },
    }
    return objects, files


def test_gcs_signature_mirror_downloads_active_checksum_verified_snapshot(tmp_path):
    objects, files = _snapshot()
    mirror = GcsClamAVSignatureMirror(FakeBucket(objects), prefix="clamav/signatures", directory=tmp_path)

    mirror.sync()

    snapshot_dir = tmp_path / "snapshots" / ("a" * 32)
    assert json.loads((tmp_path / "active.json").read_text()) == {"snapshot": "a" * 32}
    assert {name: (snapshot_dir / name).read_bytes() for name in files} == files
    assert (snapshot_dir / "manifest.json").is_file()


def test_gcs_signature_mirror_fails_closed_on_checksum_mismatch(tmp_path):
    objects, _files = _snapshot(corrupt_checksum=True)
    mirror = GcsClamAVSignatureMirror(FakeBucket(objects), prefix="clamav/signatures", directory=tmp_path)

    with pytest.raises(MalwareScannerUnavailable):
        mirror.sync()

    assert not (tmp_path / "active.json").exists()
