# Phase 1 Hardening

H1/H2/H3 implemented locally. Production dispatch, original Parser, canonical v1
and historical golden files remain unchanged. The native authority is
`idp.evidence.contracts`; comparison serialization stays test-only.

## Findings and changes

| Scope | Before | After |
|---|---|---|
| H1 | Structural validation allowed nested foreign Parser objects | Recursive boundary validation rejects Parser objects in NativeExtraction, finalization/evaluation options, admission, verifier identity and work responses |
| H2 | Empty finalize raised generic legacy ValueError | Public finalize raises EmptyNativeError (ValueError subclass); content_status explicitly reports NO_NATIVE_CONTENT or CONTENT_PRESENT. Legacy extract_source retains exact ValueError behavior |
| H3 | NativeExtraction held NativeTextResult directly as _text, with an external test dependency | Engine-owned typed _NativeCompletionContext encapsulates detached internals; external modules/tests use public fields, with AST enforcement |

Changed product files: `idp/pdf/native/result.py`, `engine.py`.
Changed existing test: `tests/test_phase1.py`; added
`tests/test_phase1_hardening.py`. This report consolidates contract, empty-state,
finalization, PR and final reports to avoid duplicate documents.

## Contracts and lifecycle

NativeExtraction public fields retain source bytes/admission, policy, page geometry,
page facts, observations, figures, diagnostics and figure status. Content status
is derived; NO_NATIVE_CONTENT never means BLANK. Empty finalization retains the
input unchanged, creates no observation or manifest and requires acquisition/merge.
Figure-only native results remain finalizable. Mixed pages retain individual facts.

Completion context contains the immutable native text result with deeply frozen
summary, blocks, spans, reports and correction fingerprint. It contains no open
source, file, subprocess or PDFium handle. It is internal, not a serialization
contract. Python privacy is conventional; runtime namespace validation and tests
protect supported boundaries. The engine alone consumes completion context; result
construction validates/freezes it. Acquisition/merge callers use public observations,
traces, IDs and page facts, without modifying internals.

Finalization order remains: combine/reindex native observations and figures;
construct and bind source record/manifest; extract native structures; attach
captured facts; layout once; reconcile once; quality evaluation and contract
validation. Raw native evidence is never mutated. Existing full-record comparison
and single-pass tests continue to verify these properties.

## Phase 2 extension design

No merged-input parameter is published. Unsupported prepared_input raises TypeError
instead of silently running native-only completion. Phase 2 must introduce a typed
prepared record with exact source SHA/admission, IDP-only observations and traces,
validated global IDs, preserved raw/source candidates and appended evidence. Its
implementation must replace native-only observation preparation before binding,
structures/layout/reconciliation, and accept empty native inputs only once real
acquisition content exists. That addition can be keyword-only on finalize while
preserving the present native-only call. EvidenceMerger and OCR execution remain
unimplemented, as required.

## Validation and limits

Baseline Docker reproduced 113 PASS, 2 strict XFAIL. Targeted original Phase 1
suite after boundary/context changes: 56 PASS; new hardening tests: 4 PASS.
Final Docker: 117 PASS, 2 strict XFAIL, no SKIP. Full original/integrated Parser
comparison, IDP canonical goldens, signatures, native/scan/mixed spikes and resource
cleanup run in that suite. The same tests enforce all 53 Parser fingerprints and
all 57 old IDP fingerprints. Historical goldens were not updated. B2/W1 remain
known defects; no XPASS. fitz warning remains visible.

Full Windows regression for this hardening revision: NOT RUN; targeted Windows
checks passed. Remote CI, heavy models, real-book benchmark: NOT RUN. Phase 0
historical acceptance limitation remains unchanged. No production or Phase 2
completion claim is made.

## Rollback and risk

Revert this hardening's result.py/engine.py changes together with its test updates;
restore the pre-hardening Phase 1 versions, not the original IDP ZIP. H1's deliberate
behavior change is rejection of previously tolerated foreign Parser instances.
H2 changes only the new public finalize empty error to a ValueError subclass.
H3 changes private constructor state; external code must not construct or modify
completion context. Existing public extraction outputs remain data-equivalent.

Status: COMPLETE for the requested local hardening scope after the recorded Docker
verification. Native acquisition/merged finalization remains the next phase's work.
