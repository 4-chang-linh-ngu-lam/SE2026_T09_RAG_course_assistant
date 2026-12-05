"""Operator entry point for guarded generation rollout and rollback."""

from __future__ import annotations

import argparse
import json
import tempfile

from services.document.object_store import DocumentArtifactStore

from ..indexing.artifact_store import S3CorpusStore
from ..indexing.persistent import PersistentCorpusIndexer
from ..worker.bootstrap import Runtime
from .cli import DeterministicTestEncoder
from .rollout import GenerationRolloutService


def _service(runtime, work_root):
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(runtime.ai_storage),
        runtime.indexing,
        work_root / "indexing",
        qdrant_index=runtime.qdrant_index,
    )
    return GenerationRolloutService(
        runtime.documents,
        runtime.indexing,
        DocumentArtifactStore(runtime.document_storage),
        indexer,
        runtime.qdrant_index,
        runtime.encoder,
        work_root / "rollout",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=("prepare", "expand", "parity", "switch", "rollback", "contract"),
    )
    parser.add_argument("--source-generation-id", required=True)
    parser.add_argument("--target-generation-id")
    parser.add_argument("--confirm-target-id")
    parser.add_argument("--name")
    parser.add_argument("--document-id", action="append")
    parser.add_argument("--allow-test-encoder", action="store_true")
    args = parser.parse_args()
    if not args.allow_test_encoder:
        parser.error("a versioned production encoder adapter is required")
    if args.command in {"switch", "rollback", "contract"} and (
        not args.target_generation_id
        or args.target_generation_id != args.confirm_target_id
    ):
        parser.error("switch/rollback/contract require matching target confirmation")
    runtime = Runtime(encoder=DeterministicTestEncoder())
    try:
        if runtime.qdrant_index is None:
            raise ValueError("QDRANT_URL is required")
        with tempfile.TemporaryDirectory(prefix="lumi-rollout-") as directory:
            from pathlib import Path

            service = _service(runtime, Path(directory))
            if args.command == "prepare":
                if not args.name:
                    parser.error("prepare requires --name")
                report = service.prepare(
                    args.source_generation_id,
                    args.name,
                    {
                        "encoder": runtime.encoder.identity,
                        "semantic_quality": False,
                        "rollout": "shadow",
                    },
                    document_ids=args.document_id,
                )
            elif args.command == "expand":
                report = service.expand(args.source_generation_id, _target(args))
            elif args.command == "parity":
                report = service.parity(
                    args.source_generation_id,
                    _target(args),
                    document_ids=args.document_id,
                )
            elif args.command in {"switch", "rollback"}:
                report = service.switch(
                    args.source_generation_id,
                    _target(args),
                    rollback=args.command == "rollback",
                )
            else:
                report = service.contract(args.source_generation_id, _target(args))
        print(json.dumps(report, default=str))
    finally:
        runtime.stop()


def _target(args):
    if not args.target_generation_id:
        raise ValueError("target generation ID is required")
    return args.target_generation_id


if __name__ == "__main__":
    main()
