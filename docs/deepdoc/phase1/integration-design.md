# Native API and lifecycle contract

The new packages belong to the existing IDP processing library. They add no HTTP
API, service, database schema, permission rule or production dispatch branch.
Existing `documents`, `ocr`, `orchestration`, worker and canonical v1 files remain
byte-identical to the pre-Phase-1 source inventory.

## Interfaces

```python
from idp.pdf.native.engine import PdfParsingEngine
from idp.pdf.native.preflight import PdfSource

engine = PdfParsingEngine()
with PdfSource(pdf_bytes) as source:
    native = engine.extract_native(pdf_bytes, source=source)
    # Future acquisition/merge uses this still-open source session.
    if not native.empty:
        parsed = engine.finalize(native, source=source)
```

`extract_native(data, *, glyph_corrections=None, policy=None, source=None)` returns
`NativeExtraction`. A supplied source must be open and match the exact bytes;
an explicit policy must agree with it. Without a source, this call owns a session
and closes it before returning. It performs native text/glyph extraction,
decoration, optional native figure extraction, diagnostics and per-page facts.
No structures, layout, reconciliation or gate runs at this stage. Optional figure
failure retains text and adds its original warning diagnostic; admission errors
propagate. A scan with no recognized figure and no text is a successful empty
intermediate result.

`finalize(native, *, source=None, layout_policy=None, structure_policy=None,
quality_policy=None, work_limits=None, reconciliation_policy=None)` returns the
IDP namespace's `DeepDocParseResult`. It rejects an empty intermediate using the
legacy no-content ValueError. For nonempty content it combines/reindexes text and
figures, binds original evidence/manifest configuration, attaches native
structures, attaches already collected admission/page facts, runs layout once,
reconciliation once and the existing quality gate once. No OCR or external
verification/descriptions are dispatched by this public method.

Without a source, finalization reopens a session with the captured admission
policy. This detached convenience mode is explicit. Production-style composition
and the spike supply a shared source, with one admission/open across both stages.
Supplied sources remain caller-owned on success and error; the caller's `with`
owns cleanup. Policies/admission from another source are rejected.

Calling finalize repeatedly with the same immutable input/policies creates equal
new results. It never reapplies layout to a completed result or changes the input.
`extract_source` uses the same completion implementation inside one source scope;
its original explicit verifier/runtime/describer options retain the legacy path.
The original `evaluate` controller and deferred-work behavior remain in place.

## NativeExtraction fields and invariants

| Field | Meaning and invariant |
|---|---|
| `data` | Immutable admitted bytes, excluded from repr; SHA and size must match admission. Keeps detached finalization independent of a mutable path. |
| `admission` | Original `DeepDocPdfAdmission`, including source SHA/size/page/object count and policy fingerprint. |
| `policy` | Frozen admission policy matching the captured admission SHA. |
| `geometry` | Tuple of original `PdfPageGeometry`, exactly pages 1..page_count in order, visible dimensions/CropBox/rotation retained. |
| `pages` | Tuple of original `DeepDocPageFacts` for those same pages, dimensions/rotation matching geometry. Native assessment and NO_NATIVE_TEXT survive emptiness. |
| `observations` | Decorated original native text observations with unchanged source IDs/locations/traces. No fake empty text observation. |
| `figures` | Original native figure observations, separate until finalization. Image-only scan can have figures without native text. |
| `diagnostics` | Original extraction/admission-related diagnostics, including optional figure failure. |
| `figure_status` | One of complete/partial/unavailable; preserves original manifest attribute semantics. |
| `_text` | Private original NativeTextResult: raw blocks, words/lines, report, glyph-correction fingerprint and deeply frozen summary for structural completion. Its report must match the source SHA. Not an OCR merge contract. |
| `page_count` | Derived from admission; geometry/facts must cover every page. |
| `empty` | Derived from absence of both text and figures. Does not classify the PDF as invalid or the page as blank. |

The dataclass is frozen/slotted. Sequence fields are converted to tuples and
observation IDs must be unique with locations on admitted pages. The original
evidence contracts retain all their validations and version numbers. A manifest
is never fabricated to carry an empty native result. Structures are deferred
proposals built by the original extractors only at completion, not placeholders.

## Resource ownership

`PdfSource` owns one pypdf reader, its BytesIO and a lazy PDFium document. It closes
all three, including constructor cancellation. Its close clears references first
and uses nested finally blocks, so a failing backend close does not skip other
owners. Sources are not retained in NativeExtraction or spike summaries.

Poppler continues to use bounded subprocess output, timeout and kill/wait cleanup;
reader threads, pipes and temporary input files are drained/closed by the existing
implementation. Tests execute real child processes for timeout, output overflow
and cancellation, checking termination, closed pipes and temporary files. Real
PDF tests allocate PDFium before injected extraction/finalization failures and
verify native document closure. In-process deadlines remain cooperative, as in
the original implementation; Phase 1 adds no durable cancellation runtime.
