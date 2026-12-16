# RAG Recovery and Security Runbook (Lumi AI + Document Services)

> **Scope:** Independent backup/verify/restore drills, Qdrant reconstruction, PostgreSQL role separation, S3 least-privilege credential boundaries, and zero-PII enforcement per `AGENTS.md`, `ADR-001`, and `ADR-002`. Legal backup retention/expiration schedules remain disabled until explicitly approved by Product/Legal Owners.

---

## 1. Service-Isolated Backup & Restore Drills

Backups are strictly separated per microservice. Private tutor conversations and messages (`ai.conversations`, `ai.messages`) are excluded from AI control-plane metadata backups, and `contains_secrets` is always `false`.

### 1.1 Document Service Backup (`document.*` + `lumi-documents`)

1. Optional PostgreSQL dump of the `document` schema (on the DB host / dump container):

```bash
pg_dump --format=custom --schema=document "$DOCUMENT_MIGRATE_DATABASE_URL" > /tmp/document.dump
```

2. Create & verify checksummed backup (`documents`, `document_versions`, `class_document_grants`, `outbox_events`, `audit_events` + all raw/canonical objects):

```bash
python -m ops.backup create --dest /var/backups/lumi-document --dump-file /tmp/document.dump
python -m ops.backup verify --backup-dir /var/backups/lumi-document/<BACKUP_ID>
```

3. Restore drill into an **empty disposable target** (requires double confirmation of `--confirm-backup-id`; refuses non-empty databases):

```bash
python -m ops.backup restore \
  --backup-dir /var/backups/lumi-document/<BACKUP_ID> \
  --confirm-backup-id <BACKUP_ID>
```

### 1.2 AI Service Metadata Backup (`ai.*` control plane)

Derived vector bundles (`lumi-ai-index`) and Qdrant collections (`lumi_<gen>`) are rebuildable from Document's verified canonical artifacts. Back up control-plane metadata (`retrieval_generations`, `document_indexing_runs`, `indexed_document_versions`, `tutor_configs`, `generation_provenance`):

```bash
python -m ops.backup create --dest /var/backups/lumi-ai
python -m ops.backup verify --backup-dir /var/backups/lumi-ai/<BACKUP_ID>
python -m ops.backup restore --backup-dir /var/backups/lumi-ai/<BACKUP_ID> --confirm-backup-id <BACKUP_ID>
```

---

## 2. Failure Recovery Procedures

### A. Document Deletion Consistency (`document.deleted` E2E)

When a lecturer deletes a document, Document's outbox relay calls `POST /internal/v1/document-versions/{vid}/index/delete` on `ai`:
1. `mark_version_deleted` evicts canonical/retriever caches, marks `ai.document_indexing_runs` as `DELETED`, clears `ai.indexed_document_versions` READY pointers (`error_code = 'DOCUMENT_DELETED'`), and deletes Qdrant points for that version across relevant `lumi_<gen>` collections.
2. When `ai` runs with read-only S3 credentials (`AI_S3_READ_ACCESS_KEY`), `ai-worker`'s `purge_deleted_run_artifacts` sweep deletes S3 objects under `artifact_prefix` using worker write/delete credentials and clears `artifact_prefix` / `manifest_key`.

### B. Qdrant Collection Loss / Corruption

1. **Do not reset Document state** or serve partial results. Keep `ai.indexed_document_versions` and Document canonical objects intact.
2. Create a fresh target generation (`rollout_cli prepare --name G_recover-...`).
3. Re-index all active granted document versions via `ai-worker` (`PersistentCorpusIndexer` builds S3 bundle + upserts `lumi_<new_gen>` using the exact pinned encoder and chunking/projection configuration).
4. Verify 100% coverage (`rollout_cli status`), run retrieval parity (`GenerationRolloutService.parity`), and atomically switch via `rollout_cli activate`.

### C. Object Storage (`rustfs-ai` or `rustfs-document`) Loss

- **`rustfs-ai` (`lumi-ai-index`) lost:** recreate bucket (`python -m rag.storage.bootstrap`), hydrate missing bundles only by triggering a new Blue/Green rebuild from Document canonical storage (`lumi-documents`), then verify `rag_missing_artifacts == 0`.
- **`rustfs-document` (`lumi-documents`) lost:** halt ingestion workers, restore database + objects into fresh target using `document` `ops.backup restore`, run `python -m app.modules.versions.reconcile`, verify `missing_artifacts == []`, then resume workers.

### D. Worker Crash Mid-Build

- `ai-worker` holds a lease (`lease_expires_at` on `document_indexing_runs` and `retry_after` on `indexed_document_versions`).
- Expired leases are reclaimed idempotently by `IndexingRunRepository.requeue_expired_indexing()` and logged as `lease_reclaimed`; fencing tokens (`attempt_token`) block stale workers from completing old runs.

---

## 3. Security & Isolation Checklist

### Database Role Separation (`migrator` vs `runtime`)

- **`services/ai/docker/init-ai-db.sh`:**
  - `AI_DB_USER` owns schema `ai` and executes Alembic DDL (`ai-migrate`).
  - When `AI_DB_RUNTIME_USER` is configured separately, it receives DML-only privileges (`SELECT, INSERT, UPDATE, DELETE`) on `ai.*` tables, `REVOKE CREATE` on database and schema `ai`, **`REVOKE UPDATE, DELETE ON TABLE ai.generation_provenance`** (the init script can only do this when the table exists; migration `0011_provenance_append_only` revokes UPDATE/DELETE/TRUNCATE from every non-owner grantee after the table is created, so a fresh database ends up append-only too), and zero privileges on `public`, `core`, `document`, and `learning`.
- **`services/document/docker/init-document-db.sh`:**
  - `DOCUMENT_DB_USER` owns schema `document` and executes Alembic DDL (`document-migrate`).
  - When `DOCUMENT_DB_RUNTIME_USER` is configured separately, it receives DML-only privileges on `document.*`, `REVOKE CREATE` on database and schema `document`, **`REVOKE UPDATE, DELETE ON TABLE document.audit_events`**, and zero privileges on `public`, `core`, `ai`, and `learning`.

### S3 / RustFS Credential & Bucket Separation

- `document` / `document-worker`: `DOCUMENT_S3_ACCESS_KEY` / `DOCUMENT_S3_SECRET_KEY` -> `lumi-documents` only (`rustfs-document` isolated instance in Compose).
- `ai` API replicas: prefer read/list-only `AI_S3_READ_ACCESS_KEY` / `AI_S3_READ_SECRET_KEY` -> `lumi-ai-index` only (`rustfs-ai` isolated instance in Compose).
- `ai-worker`: `AI_S3_ACCESS_KEY` / `AI_S3_SECRET_KEY` (read, write, delete, list) -> `lumi-ai-index` only.
- Backup jobs (`ops/backup.py`): separate backup bucket credentials (`lumi-documents-backup`, `lumi-ai-backup`).
- Outside `local_dev`, `Settings` fails closed if S3 or internal secrets contain `change-me` placeholders or are missing. Support Docker/Kubernetes `*_FILE` secret mounts via `rag.worker.secret_loader`.

### API Key & Network Hygiene

- External embedding/reranker adapters (`AI_EMBEDDING_API_KEY`, `AI_RERANKER_API_KEY`) strictly reject falling back to `LLM_API_KEY`.
- Observability endpoints (`/metrics.prom`, `/alerts`) require internal `X-Service-Key` authentication and expose zero PII (`user_id`, `class_id`, `school_id`, raw query text, or source excerpts never appear in metric labels or alert outputs).
- Internal datastores (`rustfs-*`, `qdrant`, `redis-cache`, `redis-quota`, `alert-sink`) run on the `internal: true` `data_plane` Docker network; host ports in Compose bind exclusively to `127.0.0.1`.
