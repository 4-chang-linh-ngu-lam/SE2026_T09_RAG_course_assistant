"""Back up and restore Testing PostgreSQL databases and Document file storage.

The command creates only disposable restore databases and extracts the storage
archive into a temporary directory inside the isolated Document container.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / ".testing"
ENV_FILE = TESTING_DIR / "testing.env"
PROJECT = "lumi-testing"
SERVICES = ("core", "document", "learning", "notification", "ai")


def _env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def _compose() -> list[str]:
    return [
        "docker", "compose", "--project-name", PROJECT,
        "--env-file", str(ENV_FILE),
        "-f", str(ROOT / "compose.yaml"),
        "-f", str(ROOT / "compose.testing.yaml"),
    ]


def _exec(service: str, argv: list[str], *, timeout: int = 60, stdin=None):
    result = subprocess.run(
        _compose() + ["exec", "-T", service, *argv],
        cwd=ROOT,
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Testing container command failed: {service}/{argv[0]}")
    return result.stdout


def _pg_dump_command(db_name: str, *, data_only: bool = False) -> list[str]:
    user = _env(ENV_FILE)["POSTGRES_USER"]
    args = ["pg_dump", "--username", user, "--dbname", db_name]
    if data_only:
        args.extend(("--data-only", "--column-inserts", "--no-owner", "--no-privileges"))
    else:
        args.append("--format=custom")
    shell = 'PGPASSWORD="$POSTGRES_PASSWORD" exec "$@"'
    return _compose() + ["exec", "-T", "db", "sh", "-c", shell, "sh", *args]


def _pg_dump_to_file(db_name: str, output_path: Path) -> None:
    with output_path.open("xb") as output:
        process = subprocess.Popen(
            _pg_dump_command(db_name), cwd=ROOT, stdout=output, stderr=subprocess.PIPE
        )
        process.communicate(timeout=600)
    if process.returncode:
        output_path.unlink(missing_ok=True)
        raise RuntimeError("PostgreSQL backup command failed")


def _pg_data_sha256(db_name: str) -> str:
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            _pg_dump_command(db_name, data_only=True),
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=errors,
        )
        assert process.stdout is not None
        for chunk in iter(lambda: process.stdout.read(1024 * 1024), b""):
            digest.update(chunk)
        if process.wait(timeout=600):
            raise RuntimeError("PostgreSQL data checksum dump failed")
    return digest.hexdigest()


def _assert_postgres_16() -> None:
    version = _exec(
        "db",
        ["sh", "-c", 'PGPASSWORD="$POSTGRES_PASSWORD" exec psql --username "$POSTGRES_USER" --no-align --tuples-only --command "SHOW server_version_num"'],
        timeout=30,
    ).decode("ascii", errors="strict").strip()
    if not version.startswith("160"):
        raise RuntimeError("Backup/restore acceptance requires PostgreSQL 16 exactly")


def _restore_dump(dump_path: Path, restore_db: str) -> None:
    user = _env(ENV_FILE)["POSTGRES_USER"]
    command = _compose() + [
        "exec", "-T", "db", "sh", "-c",
        'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_restore --username "$1" --dbname "$2" --no-owner --no-privileges',
        "sh", user, restore_db,
    ]
    with dump_path.open("rb") as backup:
        process = subprocess.Popen(command, cwd=ROOT, stdin=backup, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.communicate(timeout=600)
    if process.returncode:
        raise RuntimeError("PostgreSQL restore command failed")


def _document_storage_hashes() -> dict[str, str]:
    script = r'''import hashlib,json,os
root=os.environ["DOCUMENT_STORAGE_ROOT"]
files={}
for base,dirs,names in os.walk(root,followlinks=False):
    dirs[:]=[name for name in dirs if not os.path.islink(os.path.join(base,name))]
    for name in names:
        path=os.path.join(base,name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        relative=os.path.relpath(path,root).replace(os.sep,"/")
        digest=hashlib.sha256()
        with open(path,"rb") as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b""):
                digest.update(chunk)
        files[relative]=digest.hexdigest()
print(json.dumps(files,sort_keys=True))
'''
    output = _exec("document", ["python", "-c", script], timeout=60)
    parsed = json.loads(output)
    if not isinstance(parsed, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in parsed.items()):
        raise RuntimeError("Document storage checksum response was invalid")
    return parsed


def _archive_document_storage(archive_path: Path) -> None:
    script = r'''import os,sys,tarfile
root=os.path.realpath(os.environ["DOCUMENT_STORAGE_ROOT"])
with tarfile.open(fileobj=sys.stdout.buffer,mode="w|",format=tarfile.PAX_FORMAT) as archive:
    for base,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=[name for name in dirs if not os.path.islink(os.path.join(base,name))]
        for name in names:
            path=os.path.join(base,name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            archive.add(path,arcname=os.path.relpath(path,root).replace(os.sep,"/"),recursive=False)
'''
    with archive_path.open("xb") as archive:
        result = subprocess.run(
            _compose() + ["exec", "-T", "document", "python", "-c", script],
            cwd=ROOT,
            stdout=archive,
            stderr=subprocess.PIPE,
            timeout=600,
            check=False,
        )
    if result.returncode:
        archive_path.unlink(missing_ok=True)
        raise RuntimeError("Document file archive command failed")


def _restore_and_hash_document_storage(archive_path: Path) -> dict[str, str]:
    script = r'''import hashlib,json,os,sys,tarfile,tempfile
with tempfile.TemporaryDirectory(prefix="lumi-restore-",dir="/tmp") as target:
    with tarfile.open(fileobj=sys.stdin.buffer,mode="r|*") as archive:
        archive.extractall(path=target,filter="data")
    files={}
    for base,dirs,names in os.walk(target,followlinks=False):
        dirs[:]=[name for name in dirs if not os.path.islink(os.path.join(base,name))]
        for name in names:
            path=os.path.join(base,name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            relative=os.path.relpath(path,target).replace(os.sep,"/")
            digest=hashlib.sha256()
            with open(path,"rb") as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b""):
                    digest.update(chunk)
            files[relative]=digest.hexdigest()
    print(json.dumps(files,sort_keys=True))
'''
    command = _compose() + ["exec", "-T", "document", "python", "-c", script]
    with archive_path.open("rb") as archive:
        process = subprocess.Popen(command, cwd=ROOT, stdin=archive, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, _stderr = process.communicate(timeout=600)
    if process.returncode:
        raise RuntimeError("Document isolated restore/checksum command failed")
    parsed = json.loads(stdout)
    if not isinstance(parsed, dict):
        raise TypeError("Document restore checksum response was invalid")
    return parsed


def run(output_dir: Path) -> dict[str, object]:
    if not ENV_FILE.is_file():
        raise RuntimeError("Generated Testing environment is missing")
    resolved_output = output_dir.resolve()
    if not resolved_output.is_relative_to(TESTING_DIR.resolve()):
        raise RuntimeError("Backup output must remain inside the ignored Testing directory")
    if resolved_output.exists() and any(resolved_output.iterdir()):
        raise RuntimeError("Backup output directory must be empty; refusing to overwrite prior evidence")
    info = subprocess.run(["docker", "info"], cwd=ROOT, capture_output=True, timeout=15, check=False)
    if info.returncode:
        raise RuntimeError("Docker Testing daemon is unavailable")
    _assert_postgres_16()
    values = _env(ENV_FILE)
    output_dir.mkdir(parents=True, exist_ok=True)
    database_names = {
        "core": values["CORE_DATABASE_NAME"],
        "document": values["DOCUMENT_DATABASE_NAME"],
        "learning": values["LEARNING_DATABASE_NAME"],
        "notification": values["NOTIFICATION_DATABASE_NAME"],
        "ai": values["AI_DATABASE_NAME"],
    }
    evidence: dict[str, object] = {"status": "PASS", "databases": {}, "document_storage": {}}
    for service, database in database_names.items():
        if not re.fullmatch(r"[a-zA-Z0-9_]+", database):
            raise RuntimeError("Testing database name contains unsupported characters")
        restore_db = f"lumi_restore_{service}_{os.urandom(4).hex()}"
        if not re.fullmatch(r"lumi_restore_[a-z]+_[0-9a-f]{8}", restore_db):
            raise RuntimeError("Temporary restore database name validation failed")
        archive_path = output_dir / f"{service}.dump"
        try:
            _pg_dump_to_file(database, archive_path)
            original_data = _pg_data_sha256(database)
            user = values["POSTGRES_USER"]
            _exec("db", ["createdb", "--username", user, restore_db], timeout=60)
            _restore_dump(archive_path, restore_db)
            restored_data = _pg_data_sha256(restore_db)
            if original_data != restored_data:
                raise RuntimeError(f"Restored data checksum mismatch for {service}")
            evidence["databases"][service] = {
                "backup_bytes": archive_path.stat().st_size,
                "data_checksum_match": True,
                "data_sha256": original_data,
            }
        finally:
            _exec("db", ["dropdb", "--if-exists", "--force", "--username", values["POSTGRES_USER"], restore_db], timeout=60)

    source_hashes = _document_storage_hashes()
    storage_archive = output_dir / "document-storage.tar"
    _archive_document_storage(storage_archive)
    restored_hashes = _restore_and_hash_document_storage(storage_archive)
    if source_hashes != restored_hashes:
        raise RuntimeError("Document storage restore checksums did not match")
    evidence["document_storage"] = {
        "archive_bytes": storage_archive.stat().st_size,
        "files_verified": len(source_hashes),
        "checksums_match": True,
    }
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=TESTING_DIR / "artifacts" / f"backup-restore-{int(time.time())}")
    args = parser.parse_args()
    try:
        result = run(args.output_dir)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
