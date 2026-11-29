# Worker integration

Owner: `services/rag/idp/runtime`. This is an opt-in extension of the existing filesystem queue, not a new service or queue. `RuntimeWorker` subclasses the existing `IngestionWorker`; incoming/running/done/failed directories, attempts, heartbeats and stale leases remain authoritative. Original worker/registry sources are unchanged.

The runtime worker starts `idp.runtime.run_job`. PDF inputs go through `DeepDocService` and other supported inputs go through the existing `ingest_file` readers.

| Execution profile | Configuration of the same service |
| --- | --- |
| FAST_PREVIEW | Selective native-first processing; Tesseract, 144 DPI, 1M pixel cap |
| HYBRID | Selective native-first processing; Tesseract, 216 DPI, 4M pixel cap |
| QUALITY | Selective native-first processing; Marker CPU, 216 DPI, 4M pixel cap; lazy per-job model container |

Native-good pages do not instantiate a heavy model. QUALITY is not a claim that every acquisition is verified: unverified proposals remain REVIEW/non-retrievable under the existing publication policy. Marker is reused across pages within a job, released after the job. Reuse across unrelated jobs is deliberately absent.

## Request compatibility

Old schema-1 fields (`job_id`, `pdf_path`, `pages`, etc.) are accepted. New optional fields are normalized into reserved `metadata.deepdoc_runtime` in the same queue representation:

- `input_path`: alias of `pdf_path`, disagreement rejected.
- `execution_profile` / `processing_mode`: FAST_PREVIEW, QUALITY, HYBRID.
- `requested_canonical_version`: default 1.
- `resource_limits`, `language`, `pdf_engine`: configuration, not a different pipeline.

Missing pages means all pages; missing job ID is derived from source SHA, scope and options. Paths must resolve under allowed input roots, unknown fields are rejected. PDF admission limits apply before queue normalization reads the PDF. Non-PDF readers retain Canonical v1, even if v2 is requested; no synthetic v2 evidence is invented.

## Failure and commit behavior

The supervisor monitors child-process-tree RSS, cancellation and wall deadline. Defaults: 1024 MiB worker RSS, 1800s job deadline. Stage ResourceLedger limits remain active. Per-job deadline and attempted-backend-call counts survive retry. Errors are classified, non-retryable failures leave the queue immediately; transient failures use bounded exponential backoff and the existing max-attempt limit. Stale leases are recovered under a shared recovery lock. A parent-death watcher cancels the child if its parent process disappears.

Outputs are audited, then `commit.json` binds canonical/audit/summary hashes; only then is the existing registry updated. Runtime-result and event records identify the attempt token. Registry first-use initialization and recording are serialized by a short file lease, addressing a real two-worker initialization race. Cache commits and status writes use separate short locks/atomic writes, never inference-duration SQLite locks.

Queue `succeeded` means processing completed. Child `REVIEW` is retained separately and does not mean publication approval.

Since the IDP audit (2026-11-18), a unified PDF job is `REVIEW` whenever `run_report.json` reports any of the following:
- failed OCR pages;
- review pages;
- partial pages (regions not OCR'd);
- withheld content above `withheld_review_ratio`.

`runtime_result.json` adds `review_reasons`, `failed_pages` and `publication` (withheld/published character counts). `batch_summary.json` reports the real `audit_pass`/`quality_pass`/`production_pass`.

The persistent cross-retry backend-call budget scales with the job's page count, like the job ledger. `StageCache` accepts `max_bytes` (or `DEEPDOC_CACHE_MAX_BYTES`) and prunes least-recently-used entries when a job starts. Its identity covers the render/acquisition stage modules, not only `cache.py`.

OCR backend availability is checked when a PDF route needs OCR. A scan that cannot be acquired remains in review.

The job deadline shared across retries is intentional, as stated above. QUALITY still means Marker. Marker output has no recognition confidence, so it stays unpublished. Changing either is an owner decision (audit questions Q6/Q7). No automatic indexing is performed. A consumer must use the existing publication gate and verify the artifact it consumes. Registry and filesystem commits are not one distributed transaction; retry regenerates publication and upserts the existing version identity.

The original legacy worker remains available byte-for-byte. This extension does not silently repair or redesign its deployment configuration.
