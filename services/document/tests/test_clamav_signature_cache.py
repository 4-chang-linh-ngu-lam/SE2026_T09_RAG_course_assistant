from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from document_service.clamav_signature_cache import (
    GcsClamAVSignatureCache,
    SignatureCacheError,
    _inspect_database,
    _parse_time,
)


class _MissingObject(OSError):
    code = 404


class _Blob:
    def __init__(self, bucket, name):
        self.bucket, self.name = bucket, name
        self.metadata = None
        self.generation = None
        self.size = None

    def reload(self):
        try:
            self.generation, data, metadata = self.bucket.objects[self.name]
        except KeyError as exc:
            raise _MissingObject from exc
        self.size, self.metadata = len(data), dict(metadata)

    def download_as_bytes(self, *, if_generation_match):
        generation, data, _ = self.bucket.objects[self.name]
        if generation != if_generation_match:
            raise OSError("generation mismatch")
        return data

    def download_to_file(self, output, *, if_generation_match):
        output.write(self.download_as_bytes(if_generation_match=if_generation_match))

    def upload_from_filename(self, path, *, if_generation_match):
        with open(path, "rb") as source:
            data = source.read()
        self._upload(data, if_generation_match)

    def upload_from_string(self, data, *, content_type, if_generation_match):
        del content_type
        self._upload(data, if_generation_match)

    def _upload(self, data, if_generation_match):
        old = self.bucket.objects.get(self.name)
        if if_generation_match == 0 and old is not None:
            conflict = OSError("generation precondition failed")
            conflict.code = 412
            raise conflict
        generation = (old[0] if old else 0) + 1
        self.bucket.objects[self.name] = (generation, bytes(data), dict(self.metadata or {}))
        self.generation, self.size = generation, len(data)


class _Bucket:
    def __init__(self):
        self.objects = {}

    def blob(self, name):
        return _Blob(self, name)


class _Client:
    def __init__(self):
        self.value = _Bucket()

    def bucket(self, _name):
        return self.value


@pytest.fixture
def signature_cache(tmp_path):
    now = datetime(2026, 12, 5, tzinfo=UTC)
    client = _Client()
    cache = GcsClamAVSignatureCache(
        "mvp-test", tmp_path / "local", client=client,
        inspector=lambda _directory: now - timedelta(hours=1), clock=lambda: now,
    )
    return cache, client, now


def _fake_freshclam(monkeypatch, files=None, *, exit_code=0, commands=None):
    import document_service.clamav_signature_cache as module

    monkeypatch.setattr(module.shutil, "which", lambda _name: "freshclam")

    def run(command, **kwargs):
        del kwargs
        if commands is not None:
            commands.append(command)
        if exit_code:
            raise subprocess.CalledProcessError(exit_code, command)
        directory = next(
            argument.split("=", 1)[1]
            for argument in command
            if argument.startswith("--datadir=")
        )
        for name, data in (files or {"main.cvd": b"main", "daily.cvd": b"daily"}).items():
            (module.Path(directory) / name).write_bytes(data)

    monkeypatch.setattr(module.subprocess, "run", run)


def test_freshclam_uses_a_single_datadir_argument(signature_cache, monkeypatch):
    cache, _client, _ = signature_cache
    commands = []
    _fake_freshclam(monkeypatch, commands=commands)

    cache.refresh_from_upstream()

    assert len(commands) == 1
    assert sum(argument.startswith("--datadir=") for argument in commands[0]) == 1
    assert "--datadir" not in commands[0]


def test_parse_sigtool_documented_build_time_with_utc_offset():
    assert _parse_time("05 Dec 2026 15:52 +0000") == datetime(2026, 12, 5, 15, 52, tzinfo=UTC)


def test_parse_build_time_rejects_missing_timezone():
    with pytest.raises(SignatureCacheError, match="must have a timezone"):
        _parse_time("05 Dec 2026 15:52")


def test_freshness_uses_main_and_daily_not_unchanged_bytecode_database(tmp_path, monkeypatch):
    import document_service.clamav_signature_cache as module

    for name in ("main.cvd", "daily.cvd", "bytecode.cvd"):
        (tmp_path / name).write_bytes(b"signature")
    monkeypatch.setattr(module.shutil, "which", lambda _name: "sigtool")
    builds = {
        "main.cvd": "05 Dec 2026 15:51 +0000",
        "daily.cvd": "05 Dec 2026 15:52 +0000",
        "bytecode.cvd": "01 Jan 2000 00:00 +0000",
    }

    def sigtool(command, **kwargs):
        del kwargs
        filename = module.Path(command[-1]).name
        return subprocess.CompletedProcess(
            command, 0, stdout=f"Build time: {builds[filename]}\n", stderr=""
        )

    monkeypatch.setattr(module.subprocess, "run", sigtool)

    assert _inspect_database(tmp_path) == datetime(2026, 12, 5, 15, 51, tzinfo=UTC)


def test_freshness_requires_main_and_daily_databases(tmp_path, monkeypatch):
    import document_service.clamav_signature_cache as module

    for name in ("main.cvd", "bytecode.cvd"):
        (tmp_path / name).write_bytes(b"signature")
    monkeypatch.setattr(module.shutil, "which", lambda _name: "sigtool")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout="Build time: 05 Dec 2026 15:51 +0000\n", stderr=""
        ),
    )

    with pytest.raises(SignatureCacheError, match="Main and daily"):
        _inspect_database(tmp_path)


def test_refresh_publishes_immutable_snapshot_and_installs_verified_files(
    signature_cache, monkeypatch
):
    cache, client, _ = signature_cache
    _fake_freshclam(monkeypatch)
    snapshot = cache.refresh_from_upstream()
    installed = cache.install_latest()
    assert installed.is_dir()
    assert (installed / "main.cvd").read_bytes() == b"main"
    assert (installed / "daily.cvd").read_bytes() == b"daily"
    assert client.value.objects["clamav/signatures/active.json"][1] == json.dumps(
        {"snapshot": snapshot}, separators=(",", ":")
    ).encode()


def test_install_rejects_corrupt_object_and_does_not_publish_local_snapshot(
    signature_cache, monkeypatch
):
    cache, client, _ = signature_cache
    _fake_freshclam(monkeypatch)
    snapshot = cache.refresh_from_upstream()
    object_name = f"clamav/signatures/snapshots/{snapshot}/main.cvd"
    generation, _, metadata = client.value.objects[object_name]
    client.value.objects[object_name] = (generation, b"evil", metadata)
    with pytest.raises(SignatureCacheError, match="checksum is invalid"):
        cache.install_latest()
    assert not list((cache.root).glob("snapshot-*"))


def test_install_rejects_stale_snapshot(signature_cache, monkeypatch):
    cache, _client, now = signature_cache
    _fake_freshclam(monkeypatch)
    cache.refresh_from_upstream()
    cache.clock = lambda: now + timedelta(days=4)
    with pytest.raises(SignatureCacheError, match="snapshot is stale"):
        cache.install_latest()


def test_failed_refresh_does_not_publish_pointer(signature_cache, monkeypatch):
    cache, client, _ = signature_cache
    _fake_freshclam(monkeypatch, {"main.cvd": b"main"})
    with pytest.raises(SignatureCacheError, match="did not produce"):
        cache.refresh_from_upstream()
    assert "clamav/signatures/active.json" not in client.value.objects


def test_failed_upstream_refresh_preserves_current_snapshot(signature_cache, monkeypatch):
    cache, client, _ = signature_cache
    _fake_freshclam(monkeypatch)
    current = cache.refresh_from_upstream()
    _fake_freshclam(monkeypatch, exit_code=1)
    with pytest.raises(SignatureCacheError, match="could not obtain"):
        cache.refresh_from_upstream()
    pointer = json.loads(client.value.objects["clamav/signatures/active.json"][1])
    assert pointer["snapshot"] == current
