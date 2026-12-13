"""Decoupled Blue/Green generation rollout helpers (prepare, expand, parity, switch, rollback, contract)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from ..contracts.indexing import IndexingKey


def _uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _ensure_utc(dt: datetime | str | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _jaccard_overlap(source_ids: Sequence[str], target_ids: Sequence[str]) -> float:
    src = set(source_ids)
    dst = set(target_ids)
    if not src and not dst:
        return 1.0
    if not src or not dst:
        return 0.0
    return len(src & dst) / len(src | dst)


class GenerationRolloutService:
    """Orchestrates Blue/Green retrieval generation transitions via injected ports."""

    def __init__(self, indexing: Any, *, qdrant_index: Any = None):
        self.indexing = indexing
        self.qdrant_index = qdrant_index

    def prepare(self, name: str, *, configuration: dict) -> dict:
        """Create a new BUILDING generation without modifying the currently ACTIVE pointer."""
        generation = self.indexing.create_generation(
            name, status="BUILDING", configuration=dict(configuration)
        )
        return {
            "phase": "PREPARE",
            "generation": generation,
            "generation_id": str(generation["id"]),
            "publication_unchanged": True,
        }

    def expand(
        self,
        generation_id: uuid.UUID | str,
        *,
        expected_versions: Sequence[dict],
        index_version_fn: Callable[[uuid.UUID, dict], dict],
    ) -> dict:
        """Build/verify all expected document versions against the target generation."""
        gid = _uuid(generation_id)
        runs: list[dict] = []
        verified = 0
        for version_spec in expected_versions:
            result = index_version_fn(gid, version_spec)
            runs.append(result)
            run_info = result.get("run") if isinstance(result, dict) else None
            status = run_info.get("status") if isinstance(run_info, dict) else None
            if status == "VERIFIED" or (
                isinstance(result, dict) and result.get("status") == "already_verified"
            ):
                verified += 1
        return {
            "phase": "EXPAND",
            "generation_id": str(gid),
            "total": len(expected_versions),
            "verified": verified,
            "runs": runs,
        }

    def parity(
        self,
        source_generation_id: uuid.UUID | str,
        target_generation_id: uuid.UUID | str,
        *,
        queries: Sequence[dict],
        retrieve_fn: Callable[[uuid.UUID, dict], Sequence[str]],
        min_overlap: float = 0.8,
    ) -> dict:
        """Compare top-k retrieval chunk ID overlap without logging or returning query PII."""
        if not 0.0 <= min_overlap <= 1.0:
            raise ValueError("min_overlap must be between 0.0 and 1.0")
        source_gid = _uuid(source_generation_id)
        target_gid = _uuid(target_generation_id)
        cases: list[dict] = []
        all_cases_valid = True

        for idx, query in enumerate(queries):
            src_hits = list(retrieve_fn(source_gid, query) or ())
            dst_hits = list(retrieve_fn(target_gid, query) or ())
            if src_hits and not dst_hits:
                all_cases_valid = False
            overlap = _jaccard_overlap(src_hits, dst_hits)
            cases.append(
                {
                    "index": idx,
                    "overlap": round(overlap, 6),
                    "source_count": len(src_hits),
                    "target_count": len(dst_hits),
                }
            )

        mean_overlap = (
            sum(case["overlap"] for case in cases) / len(cases) if cases else 0.0
        )
        passed = bool(cases) and all_cases_valid and mean_overlap >= float(min_overlap)
        return {
            "phase": "PARITY",
            "source_generation_id": str(source_gid),
            "target_generation_id": str(target_gid),
            "passed": passed,
            "mean_overlap": round(mean_overlap, 6),
            "min_overlap": float(min_overlap),
            "cases": cases,
        }

    def switch(
        self,
        target_generation_id: uuid.UUID | str,
        *,
        expected_keys: list[IndexingKey],
        retire_generation_id: uuid.UUID | str | None = None,
        quality_gate_passed: bool = True,
    ) -> dict:
        """Atomically activate target_generation_id after coverage and quality/parity gates."""
        if not quality_gate_passed:
            raise ValueError("quality or parity gate did not pass")
        activated = self.indexing.activate_generation(
            target_generation_id,
            expected_keys,
            retire_generation_id=retire_generation_id,
        )
        return {
            "phase": "SWITCH",
            "generation": activated,
            "generation_id": str(activated["id"]),
            "status": activated["status"],
        }

    def rollback(self, target_generation_id: uuid.UUID | str | None = None) -> dict:
        """Atomically roll back to a retained RETIRED generation without rebuilding."""
        activated = self.indexing.rollback_generation(target_generation_id)
        return {
            "phase": "ROLLBACK",
            "generation": activated,
            "generation_id": str(activated["id"]),
            "status": activated["status"],
        }

    def contract(
        self,
        retired_generation_id: uuid.UUID | str,
        *,
        grace_seconds: float = 86400.0,
        now: datetime | None = None,
        dry_run: bool = True,
        delete_collection_fn: Callable[[uuid.UUID], Any] | None = None,
    ) -> dict:
        """Reclaim a RETIRED generation collection only after the rollback grace period."""
        if grace_seconds < 0:
            raise ValueError("grace_seconds must be non-negative")
        gid = _uuid(retired_generation_id)
        generation = self.indexing.get_generation(gid)
        if generation is None:
            raise ValueError("generation not found")
        if generation.get("status") != "RETIRED":
            raise ValueError("contract requires RETIRED generation")

        current_now = _ensure_utc(now) or datetime.now(UTC)
        updated_at = _ensure_utc(generation.get("updated_at")) or _ensure_utc(
            generation.get("created_at")
        )
        age_seconds = (
            max(0.0, (current_now - updated_at).total_seconds())
            if updated_at is not None
            else 0.0
        )
        eligible = age_seconds >= float(grace_seconds)
        deleted = False
        if eligible and not dry_run:
            if delete_collection_fn is not None:
                deleted = bool(delete_collection_fn(gid))
            elif self.qdrant_index is not None:
                deleted = bool(self.qdrant_index.delete_collection(generation_id=gid))
        return {
            "phase": "CONTRACT",
            "generation_id": str(gid),
            "status": generation["status"],
            "age_seconds": round(age_seconds, 3),
            "grace_seconds": float(grace_seconds),
            "eligible": eligible,
            "dry_run": bool(dry_run),
            "deleted": deleted,
        }


def prepare_generation(indexing: Any, name: str, *, configuration: dict) -> dict:
    return GenerationRolloutService(indexing).prepare(name, configuration=configuration)


def activate_generation(
    indexing: Any,
    target_generation_id: uuid.UUID | str,
    *,
    expected_keys: list[IndexingKey],
    retire_generation_id: uuid.UUID | str | None = None,
    quality_gate_passed: bool = True,
) -> dict:
    return GenerationRolloutService(indexing).switch(
        target_generation_id,
        expected_keys=expected_keys,
        retire_generation_id=retire_generation_id,
        quality_gate_passed=quality_gate_passed,
    )


def rollback_generation(
    indexing: Any, target_generation_id: uuid.UUID | str | None = None
) -> dict:
    return GenerationRolloutService(indexing).rollback(target_generation_id)
