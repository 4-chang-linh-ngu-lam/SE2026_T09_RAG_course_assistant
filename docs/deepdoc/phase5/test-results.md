# Execution evidence

Local dates: 2026-11-17–18. No production enablement. Immutable verification code inventory: [after-source.json](after-source.json), [snapshot metadata](snapshot.json). Baseline: 267 passed, 2 strict XFAIL, 226.41s in the existing CPU Docker environment before Phase5.

## Final regression

| Environment | Actual result |
| --- | --- |
| Docker core, full `tests colab/tests`, delivery image, run 1 | **306 PASS, 1 SKIP, 2 strict XFAIL**, 78.06s |
| Same Docker image/runtime, run 2 | **306 PASS, 1 SKIP, 2 strict XFAIL**, 86.82s |
| Isolated DOCX interpreter, real reader/source immutability | **1 PASS** |
| Windows Python3.12, live-worktree `tests` observation | **275 PASS, 26 SKIP, 2 strict XFAIL**, 76.92s; concurrent edits prevent assigning this run the final image's exact source identity |
| Windows Python3.12, full `tests` against SHA-checked source extracted from the verified image | **275 PASS, 26 SKIP, 2 strict XFAIL**, 95.86s |
| Ruff changed/new Python sources | **PASS** |

No final FAIL or XPASS. Docker's one SKIP is the optional DOCX binding, executed separately with `/opt/deepdoc-docx/bin/python`. Windows skips cover unavailable Tesseract/advanced native tools and POSIX-specific handle checks; they do not substitute for Docker results. Historical strict XFAILs remain IDP-B2 and PARSER-W1.

Docker delivery image: `sha256:7168fe79e5eff09ed47d191871800311816201ef0530ca5445bf66ef3eb42f7e`. Same runtime source, image and test inputs for both final Docker passes. Core containers use 2 CPU, 2 GiB RAM. Model packages are isolated from that image. The source archive was extracted from this exact image, rather than copying a moving worktree. Independent concurrent native/table/publication edits are recorded in [concurrent-changes.json](concurrent-changes.json); latest worktree compatibility is not certified by the image's result.

## Covered scenarios

- Old/minimal and extended queue requests; actual child service, registry, audit/commit; opt-out legacy command.
- Native-good zero OCR; real Tesseract scan/mixed; cached acquisition reused with changed publication/Canonical version; changed OCR config invalidates.
- Checksummed/atomic cache writes, partial/corrupt entries, concurrent commits, persistent failed-call budgets.
- Actual killed subprocess at mid-page, after OCR and during output; resumed Canonical equals clean output; completed OCR is not repeated.
- Actual RSS/deadline/cancel supervision, stale queue recovery, parent-process death, transient retry/backoff and first-attempt non-retryable invalid PDF.
- Persisted absolute request deadline independent of the worker wall limit; timed tests reject waiting for the controlled30s process. Source replacement between initial hash and extraction cannot create a commit or registry row.
- Two workers claim four jobs, finish once each on attempt1; no running leftovers. Windows required a short claim lease; registry initialization required a separate short lease. Both fixes leave inference concurrent.
- TXT/MD, real DOCX, real image OCR; source immutability; selected-page publication; shadow/legacy/unified rollback.
- Serde immutable allowlist and validated roundtrip; repeated-native descriptor stability; content-free event validation/aggregation.
- Existing Phase0–4 tests, original Parser/IDP source hashes and frozen goldens.
- Existing Colab full-pipeline harness tests in Linux: real core/Tesseract; recorded structure responses are **unit contract tests**, not GPU inference proof.

## Real backend coverage and exclusions

Tesseract/PDFium/Poppler are actually executed in core tests/benchmarks. Marker CPU actually executed on two scanned pages through the new per-job model session: two acquisitions, one model load; warm run zero acquisitions/model loads. Raw results remain unverified proposals, not a quality certification. Paddle layout/formula/OCR-VL were not rerun for Phase5; previous Phase4 coverage and OOM remain separate evidence.

GPU PP-Structure Colab end-to-end inference, GPU scheduling, real long textbook scans, complex table TEDS and formula accuracy across a real corpus are **NOT RUN/NOT MEASURED**. Windows Colab scan tests need Tesseract and failed in an exploratory invocation without it; the supported Linux invocation passes. They were not edited to hide that environment limitation.

## Resolved exploratory failures

1. Concurrent original registry schema initialization: fixed via runtime-only lease; original registry unchanged.
2. Global optional Pandoc binding changed historical TXT parsing: isolated DOCX interpreter; historical goldens unchanged.
3. Windows concurrent claim and parent-death SIGTERM semantics: short claim lease and explicit owned-resource cleanup/failed result on Windows; final platform tests pass.
4. Requeue/classification race: short transition lease keeps a second worker from claiming a job before non-retryability/backoff is recorded. Actual Windows child termination is now timed and uses captured owned descendants.
5. An in-flight concurrent PageSignals contract edit caused one exploratory parent/child schema mismatch. No other author's work was reverted; the final Docker results use an immutable image and the source archive records that exact revision.

Exploratory logs are retained alongside final logs; failed runs were not relabeled as success. Evidence copies are in [evidence](evidence/); numeric benchmark/resume records are linked from the performance report.

## Reproduce

Build `docker build -f services/rag/Dockerfile.phase5 -t lumi-rag-phase5:local services/rag`, then run `docker run --rm --memory 2g --cpus 2 lumi-rag-phase5:local` twice. Run the DOCX test with `/opt/deepdoc-docx/bin/python -m pytest tests/test_phase5.py::test_docx_dispatch_and_source_immutability -q -p no:cacheprovider`. The base image `lumi-rag-phase4:local` must already be present. The Windows command is `services/rag/.venv/Scripts/python.exe -m pytest services/rag/tests -q -p no:cacheprovider` from the repo root.
