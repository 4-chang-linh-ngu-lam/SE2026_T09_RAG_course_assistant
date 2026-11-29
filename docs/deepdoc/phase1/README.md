# DeepDoc Phase 1 delivery

Status: **PHASE 1 COMPLETE within the requested native integration scope**, local
execution on 2026-11-17. Docker: **113 passed, 2 strict XFAIL, no skips**.
Windows: **109 passed, 1 skipped, 2 strict XFAIL**. See
[execution and compatibility evidence](test-results.md).

The native core is available under `services/rag/idp/pdf/native`; immutable
evidence contracts are under `services/rag/idp/evidence/contracts.py`.
Production ingestion still uses its existing implementation. All 57 preexisting
IDP Python files and all 53 original Parser files retain their pre-Phase-1 hashes.
No frontend/Core changes were made by this phase, and no commit or remote PR was
created. Existing unrelated edits and deletions were preserved.

The working branch is `assignment/23001878-vt033-notification-config`. The
working tree, architecture report v1.1, Phase 0 delivery and the supplied Phase 1
task were inspected before implementation. Actual source matches the reported
IDP/Parser package locations. The v1.1 six-stage sequence takes precedence over
the older 35-PR roadmap. No repository/source conflict required stopping work.

## Run locally

From the repository root:

```powershell
docker build -f services/rag/Dockerfile.phase0 -t lumi-rag-phase1:local services/rag
docker run --rm lumi-rag-phase1:local
docker run --rm lumi-rag-phase1:local python -m tools.native_spike tests/fixtures/generated/mixed.pdf
```

From `services/rag`, with its Python 3.12 environment and Poppler on PATH:

```powershell
python -m tools.native_spike tests/fixtures/generated/scan.pdf
python -m pytest tests -q
```

The spike emits JSON diagnostics and per-page previews. It does not run OCR or
send content to indexing. A page with images and no native text reports
`OCR_REQUIRED`; insufficient native evidence reports `NO_NATIVE_CONTENT_REVIEW`,
including a genuinely blank synthetic page. These previews are diagnostic and
do not implement the production Router.

## PR 1.1 — selective native integration

Added 23 implementation modules plus five package initializers. The exact file
mapping, original hashes, relocation hashes and dependency edges are recorded in
[relocation-manifest.json](relocation-manifest.json). The import-only stage is
reviewable in [pr-1.1.patch](pr-1.1.patch). Source headers/docstrings were retained;
the matching supplied upstream LICENSE and provenance NOTICE are included.

The original `PdfParsingEngine`, glyph inspection/recovery, native text/figure/
table/math extraction, layout, reconciliation, budget and quality implementations
were reused. Relative imports became explicit IDP namespace imports. Neither
legacy non-PDF parsers nor `RAGFlowPdfParser` were brought into IDP. Evidence IDs,
SHA rules, validation, source/raw candidate semantics and contract version 11
were preserved. `position_tags.py` is not in the engine dependency closure.

Initial targeted verification: **17 passed** on Windows, including eleven full
record comparisons, public signature compatibility, evidence validation and
imports from repository/service directories. Final Docker also exercises every
native module. Risk: namespace relocation and future source divergence; controlled
by import checks, original fingerprints, complete record comparisons and the
ownership policy below. Rollback after reversing later patches: reverse PR 1.1
to remove these additions; production IDP needs no dispatch change.

## PR 1.2 — extraction and finalization

Added `NativeExtraction` in `native/result.py`. Updated only the integrated
`engine.py`, `analysis.py` and `preflight.py`: `extract_native`, `finalize`, shared
legacy completion, manifest-independent page facts and explicit resource ownership.
Added synthetic supplemental fixtures and targeted contract/error/resource tests.
See [integration-design.md](integration-design.md) and [pr-1.2.patch](pr-1.2.patch).

Empty native content is represented before constructing a source-bound manifest.
The existing `extract_source` signature, return shape, default errors, layout,
quality and admission outputs remain compatible. Structures, manifest binding,
layout, reconciliation and quality assessment occur during finalization. The new
public APIs have no OCR/verifier/describer dispatch; explicitly supplied legacy
runtime/describer behavior is retained in the old API's shared completion path.

`PdfSource` owns the supplied BytesIO as well as its reader and lazy PDFium handle.
Cleanup now also covers constructor cancellation and closes remaining owners even
if a backend close raises. This is an intentional integrated resource fix; the
original Parser is unchanged. Initial targeted verification: **45 passed**.
Final coverage adds all four rotations with an offset CropBox. Risk: stage ordering
or ownership changes; full record equality and single-pass/session instrumentation
cover these changes. Rollback: reverse PR 1.2 after PR 1.3; this restores the
integrated monolithic engine without changing production IDP.

## PR 1.3 — native/scan/mixed spike

Added `native/spike.py` with `run_native_spike` and its own CLI. One owned
`PdfSource` spans admission, native extraction, facts and optional finalization.
Added real-PDF native, scan, four-page mixed, blank, failed optional figure and
CLI tests. See [pr-1.3.patch](pr-1.3.patch) and actual
[spike-results.json](spike-results.json). The first spike suite passed **52 tests**;
the final Phase 1 suite has **56 passing tests** in each tested environment.

Risk: a preview may understate OCR needs on a text-bearing page with embedded
image text. This limitation is explicit; region routing belongs to the next
phase. Rollback: reverse PR 1.3 to remove the standalone spike and its tests.

The patches form a local review sequence, not remote PRs. Their product/test
contents reconstruct the final files; reporting documents describe the sequence.

## Ownership and provenance

IDP owns ongoing integration through `idp.pdf.native` and `idp.evidence`. The
unchanged Parser tree remains the compatibility implementation for existing
external RAGFlow callers and the Phase 1 comparison oracle. IDP does not import
that package. Contract classes in the two namespaces are distinct Python types;
Phase 2 must use IDP types consistently rather than mixing instances across them.

This is a selective fork with a controlled compatibility reference, not two
independently evolving product implementations. For an upstream fix, identify
its original module in the relocation manifest, port the reviewed change into
IDP, add its regression and rerun full compatibility checks. Preserve historical
golden/source files; document any intentionally changed behavior in a new versioned
record. Changes to the legacy reference require a separate reviewed compatibility
decision; the current fingerprint test deliberately prevents silent drift.
Future deduplication/shims belong to a separately reviewed cleanup stage.

## Remaining issues and Phase 2 handoff

- IDP-B2 and PARSER-W1 remain the two strict known-defect XFAILs. They were not
  repaired or hidden in Phase 1. B1 and P2 remain passing regressions.
- Phase 0's historical Parser baseline capture-order limitation remains recorded
  as PARTIAL historical acceptance; this task explicitly allows proceeding when
  the reproduced regression has no unexplained failure.
- The Windows environment lacks Tesseract, so one real OCR test skips there;
  Docker executes it and the Fast/fallback OCR goldens successfully.
- Remote CI, Paddle/model execution, large real-book accuracy, throughput and
  concurrency stress benchmarks: **NOT RUN**. No performance improvement is claimed.
- Existing `fitz` deprecation warning remains visible.

Phase 2 receives the source-scoped `extract_native(data, source=...)`, detached
immutable `NativeExtraction`, admission/geometry/page facts, original text and
figure observations with evidence, and the native-only `finalize` boundary.
`_text` is private native completion state; structures are intentionally built
only during finalization. Empty results require acquisition/merge before a legacy
manifest can exist. Adding merged inputs to finalization needs its own contract
and tests. No EvidenceMerger, OcrAcquirer, coordinate transform chain, canonical v2,
worker migration or Unified production pipeline is implemented by Phase 1.

All requested Phase 1 architecture, native/empty/mixed functionality, compatibility,
resource and local Docker test gates are evidenced. Their scope is the supplied
synthetic fixtures and controlled error paths, not a claim of production rollout.


## Subsequent hardening

See [Phase 1 Hardening](../phase1-hardening/README.md) for current namespace, empty-error and private completion contracts. Earlier `_text` descriptions above record the original Phase 1 delivery and are superseded by that report.
