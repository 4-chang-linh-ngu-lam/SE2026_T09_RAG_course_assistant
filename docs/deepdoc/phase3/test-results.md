# Phase 3 test results and final acceptance

Status: **PHASE 3 COMPLETE for the requested local opt-in pipeline scope**.
No production default migration or Phase 4 implementation is claimed.

## Actual execution

| Run | Result |
|---|---|
| Before Phase 3, Docker | 159 passed, 2 xfailed, 1 warning in 25.19s |
| Final source, Docker run 1 | 228 passed, 2 xfailed, 1 warning in 30.55s |
| Same source/image, Docker run 2 | 228 passed, 2 xfailed, 1 warning in 31.74s |
| Final source, Windows | 211 passed, 14 skipped, 2 xfailed, 1 warning in 24.66s |

Both Docker executions exited zero: FAIL=0, XPASS=0, SKIP=0. Windows skips 14
Tesseract-dependent checks because that executable is absent there; Docker runs
them. The original fitz deprecation warning remains visible. Ruff on new modules
and Phase 3 tests passed; compileall on IDP passed. No dependency/model was added.
[environment.json](environment.json) records actual Python 3.12.16, Tesseract 5.3.0,
Poppler 22.12, library versions and the unchanged lockfile SHA.

The current branch is assignment/23001878-vt033-notification-config, local HEAD
c970355e5d7654b5f27b668f9bd087126fa2ab06. All implementation is uncommitted. Existing
unrelated edits/deletions were preserved. All 57 original IDP files and 53 original
Parser files still pass their existing SHA checks. Historical goldens/signatures
were not updated. B1/P2 remain passing; B2 and original W1 remain strict XFAIL.

## Acceptance evidence

| Gate | Evidence and observed behavior |
|---|---|
| Profiling/router | 29 table-driven cases plus hidden PDF rendering mode, embedded-image/mixed fixtures; typed deterministic per-page plan with reasons, source/policy fingerprint; no OCR/render inside router |
| Native good | Service test forbids both render_page and backend construction; canonical contains native text and report has zero OCR invocations |
| Real Tesseract | Executable/traineddata checked and hashed; English scan, Vietnamese generated scan and crop reread execute real OCR in Docker; TSV text, word/line boxes, confidence and raw hashes asserted |
| Native suspect | A real replacement-glyph PDF routes region OCR through the service; nonempty crop OCR becomes alternatives while raw/source text remains native |
| CropBox/Rotate | A real rotated/cropped PDF forces real Tesseract; render geometry and all recovered PDF boxes are checked |
| Process failure | Real sleeping/nonzero subprocesses pass through bounded runner; timeout kill/wait, closed pipes/temp dirs and failed ledger settlement are asserted |
| Budget/retry | Pre-render pixel reservation blocks allocation when exhausted; common acquisition ledger tracks calls/pixels/regions; default no retry, configured maximum one quality-driven retry with distinct IDs |
| W1 | Dedicated integrated layout-v2 spanning-table test puts Grade before AFTERLEFT/AFTERRIGHT; variants cover multirow/spanning/in-column tables; source text/IDs/evidence preserved |
| Layout/gate compatibility | Native full records still compare to original Parser under default v1; v2 tests cover source retention, single layout/reconcile, and OCR transcription distinct from proof |
| Retrieval safety | Six confidence-boundary cases physically include/exclude canonical blocks; ambiguous/overlap/duplicate and unresolved candidates stay out of authoritative text; L1 is retained |
| Prepared finalization | Native, scan, mixed and native-empty acquisition go through the Phase 2 merger/finalization path and original serde validation |
| Canonical v1 | Public build_canonical used; schema is idp-canonical-1; existing ingestion artifact checker passes with emitted page/report files; no canonical-v2 schema introduced |
| Shadow | Real scan compares against Fast Tesseract legacy in isolated output; legacy canonical bytes retained; forced Unified failure preserves legacy; versioned shadow_diff contains source/config/routes/OCR/structure/review/provenance/duration summaries |
| Modes/CLI | Default service runs existing ingestion only; explicit Unified CLI uses the same service and prints no document content; Unified failure is not silently converted to legacy success |
| Regression | 159 previous passing tests retained plus 69 new Phase 3 checks; both old strict XFAILs unchanged; full suite executed twice on same final source/image |

## Controlled metrics

| Fixture | OCR calls | Published blocks | Sample seconds | Routes |
|---|---:|---:|---:|---|
| native | 0 | 2 | 0.2952 | native_only |
| scan | 1 | 1 | 0.887 | ocr_page |
| mixed | 1 | 3 | 0.9244 | native_only, ocr_page |

These are single controlled executions, not a throughput/P95 benchmark. Native
blocks retain their source observations. Scan publication deliberately filters a
line below .80; it remains in extraction and raw TSV. Mixed preserves its native
page and OCRs only the scan page. Provenance coverage is 1.0 in these samples.
See execution-samples.json and shadow-scan.json for full structured summaries.

Same-image scan comparison uses identical rendered PNG bytes, English data and
PSM 3 in existing legacy Fast and Unified Tesseract. Normalized token output is
identical (asserted in test). Against independently specified generator text, both
have CER 0.0297029702970297 and WER 0.14285714285714285. This meets the controlled
same-backend no-regression comparison with zero difference; it is not a guarantee
on other scans. Raw OCR accuracy and filtered publication completeness are distinct.
One recognized word is wrong despite high confidence, demonstrating why no lexical
proof/calibration claim is made. Vietnamese assertions verify independently chosen
phrases; Vietnamese corpus CER/WER is NOT MEASURED. Peak RAM, real-book accuracy,
P95/concurrency and remote CI are NOT RUN/NOT MEASURED.

## Handoff

The requested native/scan/mixed PDF pipeline, real Tesseract backend, v2 opt-in
layout/gate/publication, canonical v1 and shadow service are implemented and tested.
Existing production ingest/worker defaults remain untouched. Explicit legacy mode
is the rollback switch. Phase 4 can add other OCR/verification backends, advanced
structure understanding and canonical v2. No re-index or external publishing was
performed. See README.md for design, per-PR scope, risks and reverse-patch rollback.
