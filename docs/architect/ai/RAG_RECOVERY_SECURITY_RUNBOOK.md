# RAG recovery and security runbook

## Scope and approval status

This runbook covers the Document/AI data plane, not Core or Learning. Local drills
use disposable databases, buckets and Qdrant endpoints. They do not establish an
approved production RPO/RTO, legal retention period, legal hold, off-site backup,
or compliance claim. Those decisions require the operator and policy owner.

PostgreSQL is the business-state authority. Raw/canonical/corpus objects and the
PostgreSQL dumps have independent SHA-256 attestations in the backup manifest.
Qdrant is derived and is rebuilt from verified canonical text. The backup manifest
is written last; a missing or mismatched manifest fails the restore.

## Verified local baseline

The local full-system drill used backup `5f145d81-eea7-49d3-9c78-6dfde8a3d9f2`.
It copied 152 objects (36,518,888 bytes) and two PostgreSQL schema dumps. The final
fresh-target restore verified four active publication pointers and four retrieval
runs, with no missing artifacts or orphans. Measured stages were approximately
1.09 seconds for PostgreSQL, 26.18 seconds for objects, 1.43 seconds for Qdrant
rebuild/retrieval verification and 29.83 seconds total. These are small local
measurements, not a production RTO; `semantic_quality` and `rpo_rto_approved` are
both `false`.

The hardened Compose integration run passed 12 integration tests. Separate checks
verified cross-schema/DDL/audit-update denial, scoped API credentials on a real HTTP
server and RAG API HTTPS with CA validation. Drill databases, buckets, Qdrant and
test certificates were removed afterward; the original backup remains local.

A second drill used backup `9aaae639-4693-48fc-8b82-6034d385fa77` from an independent
RustFS container. The source RustFS was stopped before restore and restarted afterward.
Restore completed in 15.62 seconds with 152 objects, four active pointers and four
verified retrieval runs, without missing artifacts. This proves recovery after source
instance failure. It is not an off-site cloud or whole-host failure guarantee.

## Backup

Use a separate backup bucket and separate credentials in a real deployment:

```bash
docker compose --profile ops run --rm rag-backup
```

The JSON result contains `backup_id`, object counts, bytes and elapsed time. It
contains neither source text nor credentials. The default local backup bucket is
`lumi-rag-backup-local`; `offsite_copy_verified` remains `false`.

Backups are not automatically expired. Retention and deletion of backup generations
must not be scheduled until the retention policy and legal-hold behavior are approved.

## Restore drill

Use only disposable targets. The restore CLI refuses active database, bucket or
Qdrant targets and requires the backup ID twice. It currently requires
`--allow-test-encoder` because no production embedding adapter has been configured.
A production restore must use the exact versioned encoder from the indexing identity.

1. Create an empty database and bucket, plus a separate Qdrant container on the
   internal data network. Do not reuse an existing drill resource without reviewing
   and deleting its data explicitly.
2. Run the restore with these environment variables:

```text
RESTORE_DOCUMENT_DATABASE_URL  PostgreSQL superuser URL for the empty drill DB
RESTORE_RAG_DATABASE_URL       Same host/database with the AI schema
RESTORE_S3_BUCKET              Empty drill bucket
RESTORE_S3_ENDPOINT_URL        Independent object-storage endpoint when required
RESTORE_QDRANT_URL             Empty drill Qdrant endpoint
```

```bash
docker compose --profile ops run --rm \
  -e RESTORE_DOCUMENT_DATABASE_URL="$RESTORE_DOCUMENT_DATABASE_URL" \
  -e RESTORE_RAG_DATABASE_URL="$RESTORE_RAG_DATABASE_URL" \
  -e RESTORE_S3_BUCKET=lumi-rag-restore-drill \
  -e RESTORE_QDRANT_URL=http://lumi-rag-restore-qdrant:6333 \
  rag-backup python -m services.rag.ingestion.restore_cli \
  --backup-id BACKUP_ID --confirm-backup-id BACKUP_ID --allow-test-encoder
```

The report separates database, object, Qdrant and total restore times. Reconciliation
must report no missing referenced artifacts. `rpo_rto_approved` remains `false`.
Measure larger representative datasets before proposing an RTO.

3. Verify active versions and canonical downloads, compare Qdrant point counts and
   run retrieval parity against the source corpus. Then discard the drill database,
   bucket and Qdrant data using the operator-reviewed cleanup procedure.

## Failure runbooks

- **Worker lost:** reclaim only expired leases; attempt tokens fence stale completion.
  Inspect retry spikes and queue age before adding workers.
- **Qdrant lost:** keep PostgreSQL/canonical publication state, rebuild from verified
  canonical text and compare point counts before serving the restored generation.
- **Object storage lost:** restore into a fresh bucket. Missing raw/canonical artifacts
  must remain unservable; never treat an empty Qdrant result as evidence of absence.
- **PostgreSQL lost:** stop publication workers, restore both Document and AI schemas
  into a fresh database, restore objects and reconcile before re-enabling workers.
- **Whole site lost:** repeat the full drill at the replacement site. A separate bucket
  on the same RustFS instance is not an off-site or site-failure backup.
- **Restored lineage differs:** do not switch the active generation. Keep the target
  isolated and investigate document/version/run identity and canonical hashes.

## Security checks

- `document-migrate` and `rag-migrate` use owner URLs; API/workers use separate runtime
  roles. Runtime roles cannot create tables or read the other service schema.
- `document.operation_audit` allows runtime `INSERT`/`SELECT`, not `UPDATE`/`DELETE`.
  Audit metadata is allowlisted and excludes source keys, source text and credentials.
- API scopes are `READ`, `WRITE`, `ADMIN`. Non-local environments require scoped
  secrets of at least 32 characters; the local fallback token is not accepted.
- Previous scoped secrets can remain during a bounded rotation window. Remove them
  after all callers use the new secrets. Mounted `*_FILE` variables are supported.
- Raw input keys must be `uploads/{tenant_id}/...`. This is tenant-prefix enforcement,
  not a replacement for Core's current user/class authorization.
- RustFS/Qdrant IAM and server-side TLS must be enforced by the deployment. S3 prefix
  and capability checks in Python are defense-in-depth, not IAM proof.
- `RAG_TLS_CERT_FILE` and `RAG_TLS_KEY_FILE` enable HTTPS for the RAG API. PostgreSQL
  uses the deployment's `sslmode`; S3/Qdrant HTTPS endpoints and credentials are
  supplied through their runtime configuration. Local HTTP is not a TLS claim.

The data stores and operator jobs use the internal `rag-data` network. Core DB clients
also attach to that network to reach the Core schema; this grants no Document/AI SQL
privileges. Published local ports are loopback-only. Public dashboards, public buckets
and unauthenticated data store endpoints must not be exposed in a real deployment.
