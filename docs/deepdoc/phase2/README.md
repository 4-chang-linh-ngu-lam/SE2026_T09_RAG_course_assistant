# DeepDoc Phase 2 implementation

Local delivery, 2026-11-17. Baseline reproduced: 117 PASS, 2 strict XFAIL.
The implementation adds geometry/render provenance, opt-in acquisition and
verification executors, a shared ledger, source-preserving merger, typed prepared
finalization and allowlisted JSON serialization. Production IDP, original Parser,
canonical v1 and historical goldens remain untouched.

## PR boundaries

| PR | Files and implementation | Evidence |
|---|---|---|
| 2.1 | pdf/geometry.py, render.py: Affine, TransformStep, ImageFrame, render_page, transform_image | Matrix inverse/composition, real colored PDF region at all four rotations with offset CropBox, coordinate round-trip <=1pt; real affine image preprocessing and hash linkage |
| 2.2 | pdf/acquire.py, resource.py, verify_runtime.py: typed blocks/results/requests, BackendAcquirer, ResourceLedger, registry/runtime | First acquisition without trace, verification with native trace, fail-closed backend lookup, failed settlement, expired deadline and shared call budgets |
| 2.3 | pdf/merge.py: EvidenceMerger, PreparedExtraction, ContractViolation | New scan content, reread alternatives, ambiguity review, zero/failed results, duplicate replay/conflict, source and bounds rejection, native/scan/mixed tests |
| 2.4 | evidence/serde.py and native/engine.py prepared argument | Complete final/prepared round-trips, hostile JSON tests, native-only no-op comparison, native-empty acquisition finalization |

All Phase 2 tests are in tests/test_phase2.py. Native engine is the only existing
product file changed. Existing tests are retained. No commit/push/remote PR was
created; the worktree includes earlier uncommitted work outside this phase.

## Geometry and rendering

Affine maps x'=a*x+c*y+e, y'=b*x+d*y+f. A @ B applies B first. Each
matrix must be finite and invertible. ImageFrame begins in PDF visible display
points with top-left origin; CropBox translation/rotation is resolved by PDFium
and admitted geometry, not reapplied as an extra rotation. Native locations are
absolute points, not normalized coordinates. Pixel rectangles become four-corner
polygons through the inverse chain; axis-aligned envelopes are derived separately.

Render identity includes source SHA, page, geometry, PDFium version, DPI/limits,
ordered transformations, parameters, output size and byte hashes. Paths are not
identities. Actual output bytes have separate hashes. transform_image applies an
explicit affine resampling map and records the resulting bytes; supported steps
include crop, resize, padding, deskew, orientation and explicit EXIF transforms.
It verifies incoming bytes against the previous frame. Automatic inference of
EXIF orientation is not provided; callers supply the affine explicitly. Non-affine
warps have no supported contract. The legacy production renderer is unchanged.

## Acquisition, verification and budget

AcquisitionResult stores backend/model identity, configuration SHA, attempt identity,
raw artifact reference/hash, frame, typed OCR blocks, confidence, pixel bounds,
labels and immutable structured payloads (including table HTML and formula LaTeX).
No model is implicitly loaded. BackendAcquirer executes an explicitly injected
backend, reserves before execution and settles on both success and exceptions.

IdpVerificationRuntime implements the existing work runtime interface, checks source,
region/candidate/snapshot/backend identity and admits only append-only verification
responses. It cannot create observations. Registry selection fails when a backend
is unavailable or ambiguous. ResourceLedger is shared by acquisition and verification,
uses a lock, counts reservations once, retains failure costs, rejects duplicate work,
and limits calls, pixels, regions and CPU/GPU/REMOTE resource calls. Defaults disable
GPU/remote. Job deadline is shared; backend-specific timeouts are cooperative and
checked again after return. This is not a preemptive process-isolation scheduler.

## Merge and prepared finalization

Explicit target ID has priority but must intersect the same page. Otherwise both
IoU and smaller-area containment are considered. A unique match receives appended
recognition evidence/candidate; original text/location/raw/source candidate and
previous evidence/candidate/decision prefixes remain intact. Ambiguous multiple
matches produce a separate OCR observation with a review diagnostic. Partial
intersection retains content with matching_review. Text similarity never deletes
content. New OCR source traces use source transcription, not fabricated verification.

IDs derive from source/page/render/backend/config/artifact/region key. Exact repeated
attempts are deduplicated; conflicting payloads fail. PreparedExtraction validates
complete IDP traces, SHA and globally unique identities. Empty intermediates remain
empty; no fake manifest is constructed. Verification responses can be admitted to
existing regions without changing source selection.

finalize(native, prepared=...) consumes merged observations before binding and layout.
It checks admitted source, per-page geometry/bounds and unchanged native observations
and evidence prefixes. It then binds once, extracts native structures using private
native state, attaches facts, lays out once, reconciles once and runs the existing
gate. Empty native with real acquired content is supported. Native-empty plus no
content retains EmptyNativeError. Legacy extract_source retains its original signature
and behavior. Merger/acquisition never touch private completion state.

OCR structured payloads are preserved in OCR observation attributes and final
ocr_proposals, including serialized acquisition records with complete frames,
producer/confidence/raw artifact provenance. Native table/math extractors do not
interpret OCR table HTML or verify LaTeX. Those payloads remain unverified proposals
for later phases; they are not silently promoted to verified native structures.

## Serialization and version choice

serde.dump/load uses a separate idp-evidence-json:1 envelope and constructor-based
rehydration from a fixed module allowlist. JSON cannot request an import. Frozen
records, enums, tuples and immutable maps round-trip through original constructors.
Unknown versions/types/fields, malformed JSON, duplicate JSON keys, invalid enum,
invalid evidence source/bbox and duplicate observation identity are rejected.
No pickle, repr or validation bypass is used.

Core evidence version 11 is retained: its existing SOURCE_TRANSCRIPTION origin
already represents backend recognition without proof of lexical correctness. No
new evidence field or version-11 meaning is changed. OCR-specific provenance is a
separate typed acquisition extension, preserved as such in the prepared record
and serialized references. The existing gate explicitly distinguishes preserved
source transcription from verified source proof. This does not implement version
12 recognition-proof semantics or quality policy v2.

## Verification and limitations

See execution logs delivered alongside this report. The final full suite includes
42 new Phase 2 checks and all Phase 0/1/hardening checks. B1/P2 remain passing;
B2/W1 remain strict XFAIL. Parser fingerprints, original IDP fingerprints, native
record comparisons and platform-specific goldens remain enforced. The historical
Phase 0 capture-order limitation is unchanged. No benchmark or production OCR
accuracy is claimed. Paddle/VLM/real Tesseract acquisition in the new path, remote
CI and real-book benchmark are NOT RUN. Production routing, Tesseract adapter and
shadow mode remain Phase 3 work.

Acceptance audit: core Phase 2 implementation and local contract integration are
complete within the deterministic backend scope. The last targeted Windows run
passed 42 tests. Docker final verification is recorded in test-results.md.
Additional coverage includes native sub-line matching in multi-column/table/formula
fixtures, shared page budgets, hostile serde and post-backend timeout failure.
Partial overlaps are retained with matching_review and a diagnostic; full page
routing and policy-driven conflict resolution remain Phase 3. Unverified OCR
structures remain serialized proposals, rather than verified table/math records.


## Rollback

Remove the seven new Phase 2 modules and test_phase2.py, and revert only the
prepared-input edits in native/engine.py to the hardening revision. Do not restore
old IDP ZIPs or reset unrelated work. Since production dispatch never changed,
there is no database migration, indexing operation or production rollback step.
