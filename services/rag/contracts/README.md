# RAG contracts

This package is reserved for versioned cross-stage contracts. The extraction
does not invent a database schema or network endpoint: existing prototype
answer, chunk, index and evidence shapes remain the compatibility reference.
Contracts will be promoted here only when a stage parity test covers the
producer and consumer together.

## Per-turn conversation state

`RagPipeline.answer(request, authorize=..., conversation_state=None)` accepts an
optional `ConversationStateManager` scoped to one conversation. When supplied,
the pipeline checks current-turn grants first and clears state tied to any
source no longer granted. It may then use the remaining bounded summary/entities
to rewrite a reference query, but always retrieves current evidence; stored
snippets and source IDs are metadata, never answer evidence. Before returning a result,
the pipeline records bounded answer/evidence metadata and increments that
conversation's turn count; absent caller-reviewed entity updates, it clears the
previous entity anchors so an old subject cannot override the latest
answer. Callers own storage, authorization scope and
per-conversation isolation. The response records `trace.conversation_state`
with the state identity and updated turn count. Producer/consumer behavior is
covered by `services/rag/tests/test_conversation_state.py`.

## Immutable indexing identity and persistence

`contracts.indexing.IndexingKey` binds one derived result to a
`document_version_id`, canonical SHA-256 and a JSON indexing identity. Its
`identity_hash` covers encoder/chunking configuration; it is not an
authorization token or a publication decision.

The local data-plane adapters add these boundaries:

- `indexing.S3CorpusStore` uploads the existing corpus file contract without
  changing retrieval algorithms. All objects are private, immutable and
  SHA-256 checked. The root `manifest.json` is written last. Downloads are
  validated again through `load_index_bundle()`.
- `indexing.persistent.PersistentCorpusIndexer` composes the existing
  `build_corpus()` with artifact upload and indexing metadata. A repeated
  verified identity returns `already_verified` instead of rebuilding.
- `indexing.metadata.PostgresIndexingRepository` owns AI-schema retrieval
  generations and indexing runs. Completion requires the current attempt
  token. Generation activation requires an explicit expected-key coverage set.

The PostgreSQL schema is `ai`; migrations live in `services/rag/migrations` and
use `RAG_DATABASE_URL`. Document publication and class grants remain outside
AI ownership. The new adapters do not add a network endpoint or grant retrieval
access.

## Document ingestion to publication

`ingestion.pipeline.DocumentRagPipeline` composes the public Document and AI
interfaces into raw upload → IDP → canonical bundle → indexing → publication.
The Document-owned `active_version_id` changes only after the AI run is verified
and the canonical reference is complete. `NEEDS_REVIEW` leaves the previous
active version untouched, and publication rejects an older sequence.

Canonical bundles use `lumi-canonical-bundle-1`: the root manifest records the
source/canonical hashes and every artifact checksum, but does not hash itself.
The root manifest is uploaded last and can be verified against the separate
Document metadata hash on download. Multipart streaming, worker leases,
grace-period orphan reconciliation and Qdrant dense serving are implemented as
separate adapters around the same verified artifacts; they do not change this
publication contract.

## Lifecycle, recovery and measurement

Deletion has explicit `SOFT_DELETE` and `HARD_DELETE` modes. Hard delete is
opt-in and removes derived Qdrant/S3 data only after logical revocation; the
metadata tombstone remains idempotent. Metadata backups contain lineage only,
never source text or secrets. Artifact verification is required after restore.

Pipeline metrics include raw upload, IDP, canonical upload, indexing and
publication durations plus raw/canonical/corpus byte counts. Benchmark reports
keep semantic quality false when using the deterministic test encoder and never
invent cloud prices or retention periods.
