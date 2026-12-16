"""CLI for Blue/Green generation rollout (prepare, status, activate, rollback, contract)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from rag.contracts.indexing import IndexingKey
from rag.ingestion.rollout import GenerationRolloutService
from sqlalchemy import select

from app.common.db import Database
from app.config import Settings
from app.modules.indexing.generations import IndexingGenerationError, IndexingRunRepository
from app.modules.indexing.models import (
    GenerationStatus,
    IndexedDocumentVersion,
    IndexStatus,
)
from app.modules.indexing.service import request_build


def _parse_config(raw: str | None) -> dict:
    if not raw:
        return {}
    candidate = Path(raw)
    text = candidate.read_text(encoding="utf-8") if candidate.is_file() else raw
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise TypeError("generation configuration must be a JSON object")
    return parsed


def _load_expected_keys(
    database: Database,
    *,
    expected_file: Path | None,
    generation_id: UUID,
) -> list[IndexingKey]:
    if expected_file is not None:
        raw = json.loads(expected_file.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw:
            raise ValueError("expected-file must contain a non-empty JSON list")
        return [
            IndexingKey(
                str(item["document_version_id"]),
                str(item["canonical_sha256"]),
                dict(item["indexing_identity"]),
            )
            for item in raw
        ]

    # Taken from the versions students are served now, never from the target
    # itself: a target that misses a served version must fail the gate.
    keys = IndexingRunRepository(database.SessionLocal).expected_keys_for(generation_id)
    if not keys:
        raise ValueError("no served versions to check coverage; supply --expected-file")
    return keys


def _backfill(database: Database, generation_id: UUID) -> dict[str, Any]:
    """Queue every served version so ai-worker expands it into the BUILDING target."""
    repo = IndexingRunRepository(database.SessionLocal)
    target = repo.get_generation(generation_id)
    if target is None or target["status"] != GenerationStatus.BUILDING.value:
        raise ValueError("backfill requires a BUILDING generation")
    queued = 0
    with database.SessionLocal.begin() as session:
        rows = session.scalars(
            select(IndexedDocumentVersion).where(
                IndexedDocumentVersion.status == IndexStatus.READY,
                IndexedDocumentVersion.document_id.is_not(None),
            )
        ).all()
        for row in rows:
            request_build(
                session,
                row.document_version_id,
                document_id=row.document_id,
            )
            queued += 1
    return {"phase": "BACKFILL", "generation_id": str(generation_id), "queued": queued}


def _check_parity_gate(parity_file: Path | None, min_parity: float | None) -> bool:
    if parity_file is None:
        return True
    report = json.loads(parity_file.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not report.get("passed", False):
        return False
    if min_parity is not None:
        overlap = float(report.get("mean_overlap", 0.0))
        if overlap < float(min_parity):
            return False
    return True


def run_cli(
    argv: list[str] | None = None,
    *,
    database: Database | None = None,
    qdrant_index: Any = None,
) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="Manage AI Blue/Green retrieval generations.")
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Create a BUILDING generation.")
    prep.add_argument("--name", required=True)
    prep.add_argument("--config-json", default=None)

    stat = sub.add_parser("status", help="Inspect active and target generation counts.")
    stat.add_argument("--generation-id", default=None)

    act = sub.add_parser("activate", help="Atomically switch ACTIVE generation after gates.")
    act.add_argument("--generation-id", required=True)
    act.add_argument("--retire-generation-id", default=None)
    act.add_argument("--expected-file", type=Path, default=None)
    act.add_argument("--parity-file", type=Path, default=None)
    act.add_argument("--min-parity", type=float, default=None)

    bf = sub.add_parser(
        "backfill", help="Queue every served version for indexing into a BUILDING generation."
    )
    bf.add_argument("--generation-id", required=True)

    rb = sub.add_parser("rollback", help="Atomically roll back to a RETIRED generation.")
    rb.add_argument("--generation-id", default=None)

    ct = sub.add_parser("contract", help="Delete retired Qdrant collection after grace window.")
    ct.add_argument("--generation-id", required=True)
    ct.add_argument("--grace-seconds", type=float, default=86400.0)
    ct.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)
    own_db = False
    if database is None:
        database = Database(Settings())
        own_db = True

    try:
        repo = IndexingRunRepository(database.SessionLocal)
        service = GenerationRolloutService(repo, qdrant_index=qdrant_index)

        if args.command == "prepare":
            result = service.prepare(args.name, configuration=_parse_config(args.config_json))
            return 0, result

        if args.command == "status":
            active = repo.active_generation()
            target_id = args.generation_id or (active["id"] if active else None)
            target = repo.get_generation(target_id) if target_id else None
            counts = repo.status_counts(target_id) if target_id else {}
            return 0, {
                "active_generation": active,
                "target_generation": target,
                "status_counts": counts,
            }

        if args.command == "activate":
            gid = UUID(str(args.generation_id))
            expected_keys = _load_expected_keys(
                database, expected_file=args.expected_file, generation_id=gid
            )
            quality_ok = _check_parity_gate(args.parity_file, args.min_parity)
            result = service.switch(
                gid,
                expected_keys=expected_keys,
                retire_generation_id=args.retire_generation_id,
                quality_gate_passed=quality_ok,
            )
            return 0, result

        if args.command == "backfill":
            return 0, _backfill(database, UUID(str(args.generation_id)))

        if args.command == "rollback":
            result = service.rollback(args.generation_id)
            return 0, result

        if args.command == "contract":
            if str(UUID(str(args.generation_id))) in repo.served_generation_ids():
                raise ValueError(
                    "generation still serves document versions; activate a covering "
                    "generation first"
                )
            result = service.contract(
                args.generation_id,
                grace_seconds=args.grace_seconds,
                dry_run=not args.apply,
            )
            return 0, result

        return 2, {"error": f"unknown command: {args.command}"}
    except (IndexingGenerationError, ValueError, TypeError) as exc:
        return 2, {"error": str(exc)}
    finally:
        if own_db:
            database.close()


def main() -> None:
    code, result = run_cli()
    print(json.dumps(result, sort_keys=True, default=str))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
