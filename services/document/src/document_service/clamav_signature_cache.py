"""Immutable GCS signature snapshots for bounded, on-demand ClamAV scans."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

try:
    from google.api_core.exceptions import GoogleAPICallError
    from google.auth.exceptions import GoogleAuthError
except ImportError:  # Local tests inject a fake bucket.
    class GoogleAPICallError(Exception):
        pass

    class GoogleAuthError(Exception):
        pass


class SignatureCacheError(RuntimeError):
    """The persisted antivirus database cannot be verified as current and safe."""


class GcsClamAVSignatureCache:
    MAX_FILES = 8
    MAX_TOTAL_BYTES = 512 * 1024 * 1024
    _SAFE_NAME = re.compile(r"^(main|daily|bytecode)\.(?:cvd|cld)$")

    def __init__(
        self,
        bucket_name: str,
        local_root: Path,
        *,
        prefix: str = "clamav/signatures",
        max_age: timedelta = timedelta(days=3),
        client=None,
        inspector=None,
        clock=lambda: datetime.now(UTC),
    ) -> None:
        if not bucket_name or not prefix or max_age <= timedelta(0):
            raise ValueError("Valid signature bucket, prefix and freshness limit are required")
        if client is None:
            try:
                from google.cloud import storage

                client = storage.Client()
            except (ImportError, GoogleAPICallError, GoogleAuthError, OSError, ValueError):
                raise SignatureCacheError("Signature cache GCS identity is unavailable") from None
        try:
            self.bucket = client.bucket(bucket_name)
        except (GoogleAPICallError, GoogleAuthError, OSError, ValueError):
            raise SignatureCacheError("Signature cache bucket is unavailable") from None
        self.root = Path(local_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.prefix = prefix.strip("/")
        self.max_age = max_age
        self.inspector = inspector or _inspect_database
        self.clock = clock
        self._lock = threading.Lock()
        self.source_build_at: datetime | None = None

    def install_latest(self) -> Path:
        with self._lock:
            now = _utc(self.clock())
            active = self.bucket.blob(f"{self.prefix}/active.json")
            try:
                active.reload()
                pointer_bytes = active.download_as_bytes(if_generation_match=active.generation)
                if (active.metadata or {}).get("lumi-sha256") != hashlib.sha256(pointer_bytes).hexdigest():
                    raise SignatureCacheError("ClamAV active pointer checksum is invalid")
                pointer = json.loads(pointer_bytes)
                snapshot = pointer["snapshot"]
                manifest_blob = self.bucket.blob(f"{self.prefix}/snapshots/{snapshot}/manifest.json")
                manifest_blob.reload()
                raw = manifest_blob.download_as_bytes(if_generation_match=manifest_blob.generation)
                expected_manifest_hash = (manifest_blob.metadata or {}).get("lumi-sha256")
                if expected_manifest_hash != hashlib.sha256(raw).hexdigest():
                    raise SignatureCacheError("ClamAV manifest checksum is invalid")
                manifest = json.loads(raw)
            except (GoogleAPICallError, GoogleAuthError, OSError, KeyError, TypeError, ValueError):
                raise SignatureCacheError("Published ClamAV signature snapshot is unavailable") from None
            created_at = _parse_time(manifest.get("created_at"))
            if created_at > now + timedelta(minutes=5) or now - created_at > self.max_age:
                raise SignatureCacheError("Published ClamAV signature snapshot is stale")
            files = manifest.get("files")
            if not isinstance(files, list) or not 2 <= len(files) <= self.MAX_FILES:
                raise SignatureCacheError("Published ClamAV signature manifest is invalid")
            if manifest.get("format") != "lumi-clamav-signatures-v1":
                raise SignatureCacheError("Published ClamAV signature format is invalid")
            if manifest.get("snapshot") != snapshot:
                raise SignatureCacheError("ClamAV pointer and manifest disagree")
            names = set()
            total = 0
            staged = Path(tempfile.mkdtemp(prefix="clamav-signatures-", dir=self.root if self.root.exists() else None))
            try:
                for item in files:
                    name = item.get("name") if isinstance(item, dict) else None
                    digest = item.get("sha256") if isinstance(item, dict) else None
                    size = item.get("size") if isinstance(item, dict) else None
                    if (
                        not isinstance(name, str) or not self._SAFE_NAME.fullmatch(name)
                        or name in names or not isinstance(digest, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or type(size) is not int or size <= 0
                    ):
                        raise SignatureCacheError("Published ClamAV signature metadata is invalid")
                    names.add(name)
                    total += size
                    if total > self.MAX_TOTAL_BYTES:
                        raise SignatureCacheError("Published ClamAV signature set exceeds size limit")
                    blob = self.bucket.blob(f"{self.prefix}/snapshots/{snapshot}/{name}")
                    blob.reload()
                    if blob.size != size or (blob.metadata or {}).get("lumi-sha256") != digest:
                        raise SignatureCacheError("ClamAV signature size differs from manifest")
                    target = staged / name
                    with target.open("wb") as output:
                        blob.download_to_file(output, if_generation_match=blob.generation)
                    if _sha256(target) != digest:
                        raise SignatureCacheError("ClamAV signature checksum is invalid")
                if not {"main.cvd", "main.cld"} & names or not {"daily.cvd", "daily.cld"} & names:
                    raise SignatureCacheError("Main and daily ClamAV databases are required")
                source_build = _parse_time(manifest.get("source_build_at"))
                if source_build > now + timedelta(minutes=5) or now - source_build > self.max_age:
                    raise SignatureCacheError("ClamAV database build is stale")
                inspected = _utc(self.inspector(staged))
                if inspected != source_build:
                    raise SignatureCacheError("ClamAV database build time differs from manifest")
                published = self.root / f"snapshot-{snapshot}-{uuid4().hex}"
                os.replace(staged, published)
                self.source_build_at = source_build
                return published
            except Exception as exc:
                shutil.rmtree(staged, ignore_errors=True)
                if isinstance(exc, SignatureCacheError):
                    raise
                raise SignatureCacheError("ClamAV signature snapshot could not be installed") from exc

    def refresh_from_upstream(self, *, freshclam: str = "freshclam", timeout: int = 300) -> str:
        if type(timeout) is not int or not 1 <= timeout <= 600:
            raise ValueError("Freshclam timeout must be between 1 and 600 seconds")
        if shutil.which(freshclam) is None:
            raise SignatureCacheError("Freshclam executable is unavailable")
        with self._lock:
            stage = Path(tempfile.mkdtemp(prefix="clamav-refresh-"))
            try:
                try:
                    subprocess.run(
                        [freshclam, f"--datadir={stage}", "--stdout", "--no-warnings"],
                        check=True, timeout=timeout, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except (OSError, subprocess.SubprocessError):
                    raise SignatureCacheError("Freshclam could not obtain current signatures") from None
                files = sorted(path for path in stage.iterdir() if path.is_file() and self._SAFE_NAME.fullmatch(path.name))
                if len(files) < 2 or not {"main.cvd", "main.cld"} & {p.name for p in files} or not {"daily.cvd", "daily.cld"} & {p.name for p in files}:
                    raise SignatureCacheError("Freshclam did not produce main and daily databases")
                build_at = _utc(self.inspector(stage))
                now = _utc(self.clock())
                if build_at > now + timedelta(minutes=5) or now - build_at > self.max_age:
                    raise SignatureCacheError("Freshclam signature database is stale")
                snapshot = uuid4().hex
                base = f"{self.prefix}/snapshots/{snapshot}"
                entries = []
                for path in files:
                    blob = self.bucket.blob(f"{base}/{path.name}")
                    digest = _sha256(path)
                    blob.metadata = {"lumi-sha256": digest}
                    blob.upload_from_filename(path, if_generation_match=0)
                    entries.append({"name": path.name, "size": path.stat().st_size, "sha256": digest})
                manifest = json.dumps({
                    "format": "lumi-clamav-signatures-v1", "snapshot": snapshot,
                    "created_at": now.isoformat(), "source_build_at": build_at.isoformat(),
                    "files": entries,
                }, sort_keys=True, separators=(",", ":")).encode()
                manifest_blob = self.bucket.blob(f"{base}/manifest.json")
                manifest_blob.metadata = {"lumi-sha256": hashlib.sha256(manifest).hexdigest()}
                manifest_blob.upload_from_string(manifest, content_type="application/json", if_generation_match=0)
                active = self.bucket.blob(f"{self.prefix}/active.json")
                try:
                    active.reload()
                    generation = active.generation
                    current_pointer_bytes = active.download_as_bytes(if_generation_match=generation)
                    if (active.metadata or {}).get("lumi-sha256") != hashlib.sha256(current_pointer_bytes).hexdigest():
                        raise SignatureCacheError("Current ClamAV pointer checksum is invalid")
                    current_pointer = json.loads(current_pointer_bytes)
                    current_snapshot = current_pointer["snapshot"]
                    current_manifest_blob = self.bucket.blob(
                        f"{self.prefix}/snapshots/{current_snapshot}/manifest.json"
                    )
                    current_manifest_blob.reload()
                    current_manifest_bytes = current_manifest_blob.download_as_bytes(
                        if_generation_match=current_manifest_blob.generation
                    )
                    if (current_manifest_blob.metadata or {}).get("lumi-sha256") != hashlib.sha256(current_manifest_bytes).hexdigest():
                        raise SignatureCacheError("Current ClamAV manifest checksum is invalid")
                    current_manifest = json.loads(current_manifest_bytes)
                    if _parse_time(current_manifest["source_build_at"]) > build_at:
                        raise SignatureCacheError("A newer ClamAV signature snapshot is already published")
                except (GoogleAPICallError, OSError) as exc:
                    if _status_code(exc) != 404:
                        raise SignatureCacheError("Current ClamAV pointer could not be validated") from None
                    generation = 0
                pointer_bytes = json.dumps({"snapshot": snapshot}, separators=(",", ":")).encode()
                active.metadata = {"lumi-sha256": hashlib.sha256(pointer_bytes).hexdigest()}
                active.upload_from_string(
                    pointer_bytes,
                    content_type="application/json", if_generation_match=generation or 0,
                )
                return snapshot
            except SignatureCacheError:
                raise
            except Exception as exc:
                raise SignatureCacheError("Signature snapshot refresh could not be published") from exc
            finally:
                shutil.rmtree(stage, ignore_errors=True)


def _inspect_database(directory: Path) -> datetime:
    if shutil.which("sigtool") is None:
        raise SignatureCacheError("sigtool is unavailable for signature validation")
    daily_builds = []
    freshness_databases = set()
    for path in directory.iterdir():
        if path.is_file() and GcsClamAVSignatureCache._SAFE_NAME.fullmatch(path.name):
            try:
                result = subprocess.run(
                    ["sigtool", "--info", str(path)], check=True, timeout=10,
                    capture_output=True, text=True,
                )
            except (OSError, subprocess.SubprocessError):
                raise SignatureCacheError("ClamAV signature integrity check failed") from None
            for line in result.stdout.splitlines():
                if line.lower().startswith("build time:"):
                    build_at = _parse_time(line.split(":", 1)[1].strip())
                    database_name = path.name.split(".", 1)[0]
                    if database_name in {"main", "daily"}:
                        freshness_databases.add(database_name)
                    if database_name == "daily":
                        daily_builds.append(build_at)
                    break
            else:
                raise SignatureCacheError("ClamAV signature build time is missing")
    if freshness_databases != {"main", "daily"}:
        raise SignatureCacheError("Main and daily ClamAV signatures failed integrity validation")
    # Main and bytecode bundles may be static; daily is ClamAV's rolling freshness signal.
    return min(daily_builds)


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise SignatureCacheError("Signature timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        try:
            parsed = datetime.strptime(value, "%d %b %Y %H:%M %z")
        except ValueError:
            try:
                parsed = datetime.strptime(value, "%d %b %Y %H:%M")
            except ValueError:
                raise SignatureCacheError("Signature timestamp is invalid") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SignatureCacheError("Signature timestamp must have a timezone")
    return parsed.astimezone(UTC)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SignatureCacheError("Signature time must be timezone-aware")
    return value.astimezone(UTC)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _status_code(error: Exception) -> int | None:
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return code
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None
