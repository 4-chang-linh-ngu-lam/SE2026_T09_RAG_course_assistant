# Document ingestion data plane

This package owns Document metadata and raw/canonical artifacts. It does not add
a public HTTP endpoint, class grants or AI indexing logic.

## Pipeline contract

`services.rag.ingestion.pipeline.DocumentRagPipeline` composes Document and AI
through their public data-plane interfaces:

```text
raw upload
  -> DocumentVersion UPLOADED
  -> IDP attempt
  -> immutable canonical bundle + completion manifest
  -> CANONICAL_READY or NEEDS_REVIEW
  -> AI indexing run VERIFIED
  -> conditional Document active_version_id switch
```

`document` PostgreSQL schema stores metadata only. Raw files and canonical
bundles are private S3 objects; canonical artifacts bind source/canonical hashes,
document/version/attempt IDs and per-file checksums. A failed Quality Gate keeps
the previous active version. Publication requires `INDEX_VERIFIED`, a complete
canonical reference and a newer sequence.

AI `document_indexing_runs` and Document versions reference each other only by
logical UUIDs. There is no cross-schema foreign key or distributed transaction.
Retry/reconciliation remains responsible for an AI-verified run whose Document
publication has not completed.

## Local migrations

Compose creates separate migration owners and runtime roles. Migrations use
`DOCUMENT_MIGRATION_DATABASE_URL` and `RAG_MIGRATION_DATABASE_URL`; API/workers use
runtime URLs without DDL or cross-schema privileges. `security-init` applies and
can rotate these grants on an existing database volume. Run migrations independently
from Core and AI:

```bash
docker compose run --rm document-migrate
docker compose run --rm rag-migrate
docker compose run --rm rustfs-init
```

For a host-run migration, set `DOCUMENT_DATABASE_URL` to the mapped localhost
PostgreSQL port and run `python -m alembic upgrade head` from this directory.
Use disposable databases only for integration tests. `DOCUMENT_TEST_DATABASE_URL`,
`RAG_TEST_DATABASE_URL` and `RAG_TEST_S3_*` enable the real end-to-end test in
`services/rag/tests/test_document_rag_pipeline.py`.

Raw upload supports bounded multipart streaming with whole-file SHA-256 and
abort-on-failure. IDP and AI workers renew leases in the background; expired
runs can be reclaimed without allowing the stale attempt to publish.
`ingestion.reconcile_cli` defaults to dry-run and only deletes expired,
unreferenced objects under `documents/` and `ai/corpora/` when `--apply` is
explicit. Qdrant serving is derived from the same verified corpus and does not
replace the Document publication pointer. The Document HTTP API is not
implemented.

## Run an existing S3 object

After both migrations and bucket initialization, an object already in S3 can be
processed without uploading it again through the Console:

```bash
python -m services.rag.ingestion.cli \
  s3://lumi-rag-local/HoangMinhQuang_1_report.pdf \
  --allow-test-encoder
```

Set `DOCUMENT_DATABASE_URL`, `RAG_DATABASE_URL` and the `RAG_S3_*` variables for
the target local services. The CLI requires `--allow-test-encoder` because it
currently supplies only a deterministic infrastructure-test encoder; output is
marked `semantic_quality: false` and must not be used as an embedding-quality
result. `PUBLISHED` means the full pipeline passed. `NEEDS_REVIEW` means the
canonical bundle was retained but indexing/publication correctly stopped.

## Deletion, recovery and measurement

`SOFT_DELETE` revokes the active pointer immediately and permits restore only
when a verified canonical artifact still exists. `HARD_DELETE` is disabled by
default; an operator must explicitly enable it on the repository. Its cleanup
removes Qdrant points, raw/canonical/corpus objects and then closes the deletion
job. Metadata tombstones remain for audit and idempotent retry. This is not a
legal retention period: no retention duration is invented by the data plane.

`MetadataRecoveryService` exports schema `lumi-document-metadata-backup-1`
without source text or secrets. Restore targets must be empty; missing artifacts
clear the restored active pointer rather than making unavailable content
servable.

`DocumentRagPipeline` and the corpus indexer emit per-stage timings and
raw/canonical/corpus byte counts. To run a small synthetic benchmark:

```bash
python -m services.rag.ingestion.benchmark_cli --documents 2 --paragraphs 20
```

Optional `--slo-seconds`, `--compute-cost-per-second-usd` and
`--storage-cost-per-gb-month-usd` are supplied by the operator. The report
includes p50/p95 stage durations, throughput, bytes and optional cost estimates.
It uses a deterministic infrastructure-test encoder and is not a semantic model
quality benchmark.


`document.operation_audit` stores append-only, allowlisted operation metadata. The
Document runtime role can insert and read audit events but cannot update or delete
them. No source text, source key or credential is allowed in audit metadata.

`SystemBackupService` stores PostgreSQL dump files and immutable artifacts in a
separate backup bucket with a checksummed manifest. Full restore requires explicit
empty targets. Qdrant can be re-embedded from verified canonical text and measured
independently from database/object restoration. These mechanisms do not set an
approved RPO/RTO or legal retention period.
