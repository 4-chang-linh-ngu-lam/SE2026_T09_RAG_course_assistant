# Phase 5 final local delivery

**Acceptance status: PARTIAL.** The local runtime integration and reliability implementation is delivered with executed regression, real OCR/model, crash-recovery, performance and rollback evidence. Full Phase5 production qualification is not complete. Phase4 remains PARTIAL; production enablement is a separate decision and was not performed.

The user explicitly selected the verified snapshot for this delivery. Final image `sha256:7168fe79e5eff09ed47d191871800311816201ef0530ca5445bf66ef3eb42f7e` passes twice:306 PASS,1 optional SKIP,2 historical strict XFAIL. Windows against the same extracted source passes275/26 SKIP/2 XFAIL. [Source ZIP](evidence/verified-source.zip), [checksums](snapshot.json), [tests/logs](test-results.md). An independent concurrent task changed native/table/publication code during this work. Some earlier changes are present in the verified image; later live-worktree edits differ. They were neither reverted nor claimed as Phase5 work. This delivery certifies the immutable snapshot, not that moving worktree.

Baseline HEAD `c970355e5d7654b5f27b668f9bd087126fa2ab06` already had uncommitted Phase0–4 work. This phase modifies three existing Python files (`idp/pdf/service.py`, `idp/evidence/serde.py`, `idp/ocr/backends/advanced.py`), adds the runtime/model-session/test modules and a separate CPU verification image. [Inventory](source-changes.json), [local before/after patch](source-changes.patch). Original Parser, original worker/registry/readers, historical tests and goldens are preserved. No commit, push, merge, production re-index or business-rule/API change was made.

## Acceptance evidence

| Group | Outcome and evidence |
| --- | --- |
| PR5.1 worker/profiles/contracts | Implemented and executed: same existing queue, opt-in service child, three configurations, old job schema, non-PDF reader preservation. [Contracts](worker-integration.md), [tests](test-results.md), [real profile matrix](evidence/profile-matrix.json). |
| PR5.2 cache/resume | Implemented and executed: render/acquisition identities, validated serde/raw checksums, atomic writes, failed-call budget persistence, policy reprojection, actual SIGKILL/resume. Native/finalization recompute intentionally. [Design and limits](stage-cache-and-resume.md). |
| PR5.3 bounded execution/performance | Implemented: per-job persistent Marker session, heavy-model lease, process RSS/deadline/cancel supervision, parent-death cleanup, concurrency sizing helper. Measured CPU scope passes; deployment-wide GPU scheduling is not qualified. [Resources](observability.md). |
| PR5.4 benchmark/regression | Executed34 core benchmark/stress runs with zero failure,9 legacy observations, actual Marker session and controlled before/after comparison; multi-document RAG comparison unchanged on available synthetic corpus. [Performance](performance-report.md), [stress](stress-test-results.md), [raw metrics](benchmark-results.json). |
| PR5.5 safe rollout/cleanup | Legacy default unchanged, shadow and rollback rehearsed locally, no legacy deletion. Global Pandoc binding was isolated after exposing a historical TXT regression. Only measured lifecycle/serde duplication was reduced. [Runbook](rollout-and-rollback.md), [compatibility](compatibility-report.md). |

## Answers to the requested delivery questions

| # | Question | Evidence-based answer |
| --- | --- | --- |
| 1 | Does the worker actually run DeepDocService? | Yes, child subprocess integration, canonical/audit/commit/registry and RAG assertions pass. It is opt-in. |
| 2 | Are FAST/QUALITY/HYBRID one runtime? | Yes. FAST native/scan and HYBRID mixed execute through the same worker/service; QUALITY uses real Marker CPU when needed. QUALITY native loads no model. Missing heavy backend produces REVIEW/non-publication, not invented success content. |
| 3 | Is the old request supported? | Yes. Existing schema1 is normalized and tested; original JobRequest/public signatures are unchanged. |
| 4 | Non-PDF regression? | TXT/MD, real DOCX and image tests pass in configured environments. DOCX binding is isolated; real legacy binary DOC extraction is NOT RUN. |
| 5 | Deterministic StageCache? | Source/page/geometry/config/request, renderer/font environment, backend package/model/weight identity, stage/contract/code version. Unknown model identity disables reuse. Exact validation and invalidation boundaries are documented. |
| 6 | Does resume skip completed OCR? | Actual kill after OCR/output: zero OCR on resume. Kill between two pages: only one remaining OCR. Canonical equals clean in all three cases. |
| 7 | Source/config invalidation? | Cache identity tests cover source/page/model/config/contract. Real changed OCR config re-runs acquisition; changed publication/Canonical version reuses acquisition and recomputes projection. |
| 8 | Retryability? | Classified failures, invalid PDF non-retryable, transient failure/backoff/recovery tested; attempted OCR budgets/deadline persist. A two-worker test guards the requeue/classification transition so a non-retryable job cannot be claimed in between. |
| 9 | ResourceLedger limits? | Existing per-document ledger remains active; persistent failed-call budgets, real supervisor RSS/deadline/cancel tests and admission limits pass. Docker model memory is separately capped. |
| 10 | Peak RAM/P95? | Core sampled peak227.74MiB on native1000; scan100139.49MiB. Per-case n=3 P95 native0.3218s, scan1.1675s, scan4 3.4684s, mixed1.1882s cold. These are local service observations, not SLAs. |
| 11 | Native OCR invocation reduction? | Native-good1/100/500/1000 pages execute zero OCR. No percentage reduction against an assumed always-OCR baseline is invented. |
| 12 | Cache hit rate? | Scan/mixed warm eligible render/acquisition lookups100%, OCR0. Native has no eligible render/OCR lookups, so its hit rate is null rather than100%. Cold misses and warm metrics are in benchmark-summary.json. |
| 13 | Leaks? | All34 benchmark rows have FD4→4; repeated-native FD test passes; real model sessions clean up. No leftover model container was observed after the model runs. No long-soak, daemon-failure or GPU-leak guarantee is claimed. |
| 14 | Real-document benchmarks? | Real engines run on generated PDFs and scanned frames. Representative uploaded Vietnamese textbooks were not available locally for this evaluation; real-book quality/latency is NOT MEASURED. |
| 15 | Long-book stress? | Generated native100/500/1000 and scan100 executed. They are repeated source-controlled pages, not naturally varied books. Dense/high-resolution scan500/1000 and long-book crash recovery are NOT RUN. |
| 16 | RAG/citations regressed? | Same8 documents/10 independently defined questions: Recall@1/5=1, MRR=1, citation correctness=1, unauthorized hits0. Compared extraction/table/figure/formula/publication metrics equal Phase4. [Comparison](rag-comparison.json). Not a QAS-06/full-corpus claim. |
| 17 | Rollback rehearsed? | Unified/shadow/legacy service paths run, schema/output isolation tested; default-false worker command dispatches to original batch. Local rehearsal only; no production migration to reverse. |
| 18 | Legacy still default? | Yes. Both original service default and new worker flag default preserve legacy; opt-in requests select unified explicitly. |
| 19 | Safe duplicated-code cleanup? | One Tesseract backend/document; one Marker model session/job; immutable memoized serde registry. Existing Parser/legacy deletion is explicitly deferred. Bytes/roundtrip/raw-text equivalence and regression evidence accompany changes. |
| 20 | What is not production-qualified? | Representative textbook/complex table/formula corpus; high-resolution/long scan and heavy concurrency soak; GPU scheduling/peak-memory qualification; daemon-failure cleanup and complete distributed-store semantics. These keep full acceptance PARTIAL. |

## Limits that affect interpretation

The worker's queue `succeeded` means execution completed. The runtime can still report REVIEW. Unverified advanced output remains blocked by the publication policy. The real Marker two-page runs publish zero blocks; their timing and raw-text equality do not establish usable RAG accuracy for scanned books. No manual correction journal or new automatic trust rule was added.

Cache durability is qualified on the local filesystem and SQLite WAL. It is not a multi-host exactly-once system or an approved shared-Drive cache. Multiple jobs can duplicate a cache-miss computation, while the first valid commit wins. Filesystem output and registry recording are not a distributed transaction. Native evidence/final output grow with content size; sequential rendering bounds page pixels, not all document memory.

Colab notebooks retain their existing entrypoints. Phase5's new worker/cache is local integration, not a claim that the whole new runtime was exercised on Colab GPU. GPU PP-Structure/PaddleOCR-VL production integration and previous Phase4 OCR-VL memory failure remain separately qualified.

## What can be used now

Use dedicated local queues/work/cache roots and opt-in CPU profiles, inspect runtime outcome/publication before consuming output, and follow the [runbook](rollout-and-rollback.md). The delivered source, reproducible benchmark drivers, artifact hashes and logs make this implementation reviewable. Enablement beyond local testing requires the outstanding corpus/resource gates; no flag was enabled globally as part of this work.
