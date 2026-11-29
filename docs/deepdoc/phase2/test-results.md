# Phase 2 execution evidence

Baseline before coding: 117 PASS, 2 strict XFAIL (Docker).
Final same-source/image full executions:

- Run 1: 159 passed, 2 xfailed, 1 warning in 23.70s
- Run 2: 159 passed, 2 xfailed, 1 warning in 25.16s

Both commands exited zero. FAIL=0, XPASS=0, SKIP=0 on Docker. The fitz warning
remains visible. Windows targeted Phase 2: 42 PASS. Windows full suite for this
revision: NOT RUN. compileall IDP passed. No model weights or dependencies were
added; Dockerfile.phase0 and requirements-phase0.lock.txt are reused unchanged.
Runtime is Python 3.12 slim Debian Bookworm with Poppler 22.12 and the pinned PDF
libraries already established by Phase 0. This is a contract integration test,
not production Tesseract/Paddle acquisition or an accuracy/throughput benchmark.

All prior golden, API, import, native equivalence, original-source fingerprints,
empty-native and resource-lifecycle checks run in each full suite. Existing
legacy canonical v1 and original Parser remain protected by their inventories.
B1/P2 pass; B2/W1 remain the two unchanged strict XFAIL tests.

New test coverage is in tests/test_phase2.py: affine inverses/composition/nonfinite/
singular checks; real rendered CropBox/four-angle geometry and measured colored
region bounds <=1pt; affine image crop/resize/padding/orientation/EXIF/deskew byte
provenance; native/scan/mixed prepared finalization; empty native plus acquisition;
zero/failed acquisition; reread append-only evidence; contained sub-line matching
for columns/tables/formulas; ambiguous many-to-one retention; duplicate replay and
conflict; source/page/bounds rejection; structured payload retention; shared calls,
resource and page budgets; missing verification backend; verification evidence
admission; post-return timeout; full prepared/final round-trips; hostile missing
fields/enum/SHA/bbox/duplicate-ID/version/corrupt JSON rejection.

Status: PHASE 2 COMPLETE for local geometry/contracts/merge/serde/prepared native
finalization with controlled backends. Production integration, canonical v2,
policy v2, real model evaluation and Phase 3 shadow routing are not enabled.
