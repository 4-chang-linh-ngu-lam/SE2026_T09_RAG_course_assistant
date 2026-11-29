# DeepDoc Phase 3 delivery

Implemented locally on 2026-11-17: a selectable Unified PDF pipeline with real
Tesseract, page/region routing, integrated layout v2, OCR gate policy v2, safe
canonical v1 projection and isolated shadow comparison. Default mode remains
**legacy**. No Core/frontend, database, worker dispatch or indexing migration was
performed. Original Parser and historical goldens are unchanged.

Baseline before coding reproduced **159 passed, 2 strict XFAIL**. Full Phase 0–3
regression reached **228 passed, 2 strict XFAIL, no skips** in Docker; repeat final
execution evidence is in [test-results.md](test-results.md). Windows full execution
reached **211 passed, 14 skipped, 2 strict XFAIL**; Tesseract-dependent tests execute
in Docker. B2 and original Parser W1 retain their historical strict XFAILs.

## Run

Build from repository root using the existing dependency environment:

```powershell
docker build -f services/rag/Dockerfile.phase0 -t lumi-rag-phase3:local services/rag
docker run --rm lumi-rag-phase3:local
```

The service and CLI share exactly the same implementation. From `services/rag`
with Python 3.12+, Poppler and Tesseract configured:

```powershell
python -m idp.pdf.service input.pdf --out output --engine unified --language vie+eng
python -m idp.pdf.service input.pdf --out output --engine legacy
python -m idp.pdf.service input.pdf --out output --engine shadow
```

For a scan comparison against the existing Fast Tesseract lane, explicitly choose
`--legacy-lane fast` in shadow mode. Default legacy mode calls `ingest_file`.
Unified does not silently fall back to legacy. Admission/contract/backend/timeout
errors retain their exceptions and produce a failure artifact. OCR unavailable
routes to explicit REVIEW with no trusted replacement content. Non-PDF formats
remain owned by their existing ingestion path.

## Implementation and PR review

| PR | Changed files and responsibilities | Tests / compatibility |
|---|---|---|
| 3.1 | New `pdf/profiling.py`, `router.py`: immutable PageSignals, RegionSignal, RoutingPolicy, RoutePlan, PdfRouter | 29 deterministic routing cases plus real hidden-layer, native/scan/mixed and embedded-image scenarios. Router performs no rendering/OCR. |
| 3.2 | New `ocr/backends/{__init__,tesseract}.py`; opt-in render precharge in existing `pdf/acquire.py`, `resource.py` | Real English/Vietnamese and region OCR, raw TSV, metadata/config/geometry/confidence, failed process settlement, bounded retry, unavailable executable/traineddata, real timeout kill/wait. Existing Phase 2 executor behavior stays default. |
| 3.3 | Opt-in v2 changes to integrated `native/layout.py`, `quality.py`, `engine.py`; new `pdf/publication.py`; minimal `merge.py` geometry correction | Integrated W1 passes; default v1 retains original comparisons. Multi-row/spanning/in-column table tests preserve source IDs/text/traces. Confidence/review/overlap selection does not delete L1 evidence. |
| 3.4 | New `pdf/service.py`, `projector.py`, `tests/test_phase3.py` | Real E2E native/scan/mixed, canonical artifact checker, single-pass layout/reconcile, CLI, default legacy and shadow isolation/failure tests. |

Reviewable patches are `pr-3.1.patch` through `pr-3.4.patch`, against the actual
pre-Phase-3 local files, not a fabricated Git commit. `before-source.json` records
that starting inventory. No commit, push, merge or remote PR was created. Six
existing integrated files changed; all 57 original IDP source files and all 53
Parser files remain protected by the earlier fingerprint tests.

## Routing and measured signals

Page profiling uses public native observations, geometry, facts and diagnostics.
It measures character/block counts, coverage, letter/garbled ratios, URL-only
noise, glyph/encoding suspicion and native figure geometry. Direct PDF rendering
mode 3/7 supplies an explicit hidden-text signal; unknown signals remain None.
Math/complex layout alone does not trigger OCR. Sparse text on an image-dominant
page can trigger full-page OCR; suspect native/image regions trigger crop OCR.
Images with unavailable geometry trigger REVIEW instead of guessing a crop.

BLANK requires a bounded render confirming white pixels, never merely absent
native text. Good native pages neither render nor initialize Tesseract. Thresholds
live in a versioned/fingerprinted RoutingPolicy; they are initial experimental
values rather than calibrated guarantees for old Vietnamese fonts or all textbooks.

## Tesseract and resources

Tesseract discovery checks requested traineddata, fingerprints its bytes and
records executable version, languages, PSM/OEM and configuration. TSV words retain
individual pixel boxes and normalized 0–1 confidence; line boxes enclose actual
words. Raw TSV files are content-addressed and referenced with SHA-256 in acquisition
and extraction artifacts. ImageFrame carries full page/crop transform provenance.

The Phase 2 BackendAcquirer and ResourceLedger execute the backend. Render allocation
is charged before rendering, including blank checks and crop buffers. Precharged
acquisition avoids double-counting those same pixels. Calls, regions, page budgets,
CPU budget, deadlines and failed attempt costs share one job ledger. At most one
optional higher-DPI retry runs, only after a measured low/empty full-page result;
there is no blind region retry or infinite loop. Default retry limit is zero.

The backend runs the direct Tesseract executable through the existing bounded
subprocess runner: enforced process timeout, kill/wait, bounded stdout/stderr,
closed pipes/temporary input and joined drain threads. Tesseract is invoked directly
without shell wrappers or descendants; tests also force a real sleeping executable
and a real nonzero exit, verifying termination, cleanup and failed ledger settlement.
Windows Tesseract execution is NOT RUN on this machine because it is absent there;
the Docker/Linux Tesseract path is verified.

## Layout, gate and publication

Layout v2 groups observations covered by native table structures into table units.
Spanning table units become page-flow barriers; contained tables remain within
their column. Cell flow follows row/column geometry and expands back to the original
source observations, without synthesizing text or moving external paragraphs into
the table. Source IDs, locations, raw candidates and evidence stay unchanged.
Default layout v1 remains available and unchanged in behavior for legacy callers.

Quality policy `pdf-quality-gate:2` scopes native NO_TEXT/glyph findings correctly:
such a finding cannot invalidate a newly acquired OCR region solely because no
native text existed. OCR ACCEPT means transcription is retained, **not** lexical
proof. The wire gate report remains the unchanged contract-v11 shape, with a v2
policy fingerprint. New publication policy `pdf-publication:2` then controls v1
retrieval content: below .60 is blocked, .60–.80 is review, and >=.80 is still
explicitly unverified OCR transcription. Unresolved source gate/model/math/table
proof, suspect native pages and ambiguous/duplicated OCR regions are not published.

Rejected text is physically absent from canonical text/markdown, so consumers
ignoring review metadata cannot ingest it accidentally. Full observations,
alternative candidates, raw artifacts and unverified table/LaTeX proposals stay
in extraction L1. A small merger correction now records partial intersections and
rejects an explicit target on the same page when its geometry does not intersect;
this closes an observed boundary gap without changing native evidence.

Native table/formula extraction remains native; OCR table/LaTeX payloads remain
unverified proposals. No specialized verifier, VLM or canonical v2 was introduced.

## Canonical, artifacts and shadow

Projection calls the existing public `build_canonical`, preserving
`idp-canonical-1`. Published blocks have source SHA/region and PDF display-point
provenance. Outputs include canonical, per-page JSON, ingestion/report envelopes,
existing audit output, extraction JSON, routes, OCR attempts, publication decisions
and run metrics. The existing `check_ingestion_artifacts` passes on projected output.
The adjacent chunking package consumes text/Markdown; this delivery does not claim
a JSON-to-chunker/index integration that the workspace does not provide.

Shadow first runs legacy to the authoritative output, then runs Unified only under
`out/shadow/<source+config hash>/`. It verifies canonical bytes were not changed,
retains legacy on Unified exceptions and writes `shadow_diff.json`. The versioned
diff includes config/engine/source identities, route/signals, OCR counts/regions,
text hashes/counts, duplicate n-grams, structures/review information, durations,
diagnostics and provenance coverage. Differences are classified as identical or
unverified, with known intentional projection/reader and environment factors listed;
the service does not automatically label every difference a regression.

## Execution evidence and limitations

[execution-samples.json](execution-samples.json) records native OCR calls = **0**,
scan = **1**, mixed = **1** only on its scan page. The scan fixture has small
low-resolution text: one line is below .80 and deliberately stays out of published
content. This is expected filtering, not missing L1 extraction. Real Vietnamese
scan and crop-reread tests assert independently specified fixture content.

The controlled same-pixel Tesseract comparison has identical OCR token output:
CER **2.9703%** and WER **14.2857%** for both legacy and Unified, measured against
the synthetic generator's independent text. See
[controlled-benchmark.json](controlled-benchmark.json). These values describe one
small scan, not production OCR quality. No accuracy gain, throughput gain or memory
reduction is claimed. Sample durations are single executions, not latency benchmarks.

Limits: no real textbook corpus, old-font accuracy benchmark, RAM peak/concurrency
benchmark, remote CI, Paddle/Marker/VLM integration or production migration was run.
PDF text hidden inside arbitrary nested form XObjects, visual text absent from native
figure detection, and language-specific quality calibration need broader evaluation.
The historical Phase 0 baseline capture-order limitation and fitz warning remain
documented. B2 is still a legacy coordinate defect; the new point geometry does not
retroactively repair old canonical outputs.

## Rollback

Keep `DeepDocConfig.engine="legacy"` (the default) or use `--engine legacy`.
No database/index rollback is needed. To remove this implementation, reverse the
four local review patches in reverse order, restoring the actual hardening/Phase 2
files, without resetting unrelated work or replacing them with old ZIP sources.
Phase 4 may add more backends, advanced verification and canonical v2; this phase
does not enable those or migrate default production dispatch.
