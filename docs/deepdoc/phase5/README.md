# Phase 5 — DeepDoc Unified Engine

**Local implementation; acceptance status: PARTIAL. Production rollout NOT PERFORMED.**

The user chose to close this delivery against the verified immutable snapshot. [Source archive](evidence/verified-source.zip), [image/archive checksums](snapshot.json), and [exact source inventory](after-source.json) identify it. Docker passes twice; Windows is also tested against source extracted from that image. Independent edits still occurring in the live RAG worktree are preserved and listed in concurrent-changes.json; the snapshot's results do not certify later edits.

Worker integration, profiles, validated render/acquisition caching, crash resume, resource supervision, persistent per-job Marker model reuse and content-free events are implemented. Remaining qualification includes representative real Vietnamese textbooks/complex structures, large scan/model stress and deployment-wide GPU scheduling. Phase4's prior partial status has not been reclassified.

| Local change group | Main files |
| --- | --- |
| PR5.1 runtime | `services/rag/idp/runtime/{worker,job_contracts,lanes,run_job}.py` |
| PR5.2 checkpoint/resume | `idp/runtime/cache.py`, existing `idp/pdf/service.py` integration |
| PR5.3 resource/performance | `runtime/{resources,supervisor,model_pool}.py`, `ocr/backends/persistent_worker.py`, immutable `evidence/serde.py` registry |
| PR5.4 verification | `tests/test_phase5.py`, `tests/phase5_crash_child.py`, `tests/evaluate_phase5.py`, separate `Dockerfile.phase5` |
| PR5.5 observability/rollback | `runtime/events.py`, opt-in flags, source integrity, this report set |

These names identify local work groups; no GitHub PR, commit or push was made.

- [Final report and acceptance limits](phase5-final-report.md)
- [Worker/contracts](worker-integration.md), [cache/resume](stage-cache-and-resume.md)
- [Performance](performance-report.md), [stress](stress-test-results.md), [raw measurements](benchmark-results.json)
- [Tests/backend coverage](test-results.md), [observability/resources](observability.md)
- [Compatibility/cleanup](compatibility-report.md), [runbook/rollback](rollout-and-rollback.md)
- [Before hashes](before-source.json), [verified-image hashes](after-source.json), [Phase5 change inventory](source-changes.json), [patch against local pre-Phase5 files](source-changes.patch), [independent concurrent changes](concurrent-changes.json)

Baseline HEAD: `c970355e5d7654b5f27b668f9bd087126fa2ab06`; existing Phase0–4 code was already uncommitted. Original Parser, original IDP production source, historical tests and goldens remain unchanged. No production re-index, permission change, database migration or legacy deletion occurred.
