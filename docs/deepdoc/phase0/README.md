# DeepDoc Phase 0 delivery

Prepared 2026-11-17. The original delivery status was **PARTIAL**. B1 and P2 fixes pass their
regressions. The real Tesseract fallback/Fast OCR baseline remains unavailable
because the executable and traineddata are absent. Paddle/model-dependent lanes
and Linux execution were not run. The GitHub workflow has not run remotely.

## Docker completion follow-up

The subsequent Docker environment uses `services/rag/Dockerfile.phase0` with
Python 3.12, Poppler, Tesseract 5 and English/Vietnamese traineddata. Its full
regression now passes **57 tests with 2 strict known-defect XFAILs and no SKIP**.
Fast OCR is checked against independently specified fixture text. Real Fast
OCR for scan/Vietnamese documents and Tesseract fallback are covered by Linux
golden. The historical Windows results below are retained as earlier evidence.

An initial direct comparison against Windows golden produced 34 differences.
Linux uses Poppler 22.12 instead of 26.09 and different filesystem paths. The
separate `linux-original.json` was captured by executing the original IDP ZIP,
verifying all IDP source hashes against the pre-fix freeze, and verifying the
untouched Parser hashes. It contains 41 cases and is accompanied by source
provenance. Existing Windows golden was preserved. Missing Linux baseline fails
the contract suite. The Linux capture is later than the initial worktree fixes,
but executes original source, and this does not erase the historical Parser
capture-order limitation described below. Overall strict historical acceptance
therefore remains PARTIAL, while the Docker OCR/Linux gap is resolved.

Build and run from the repository root:

```sh
docker build -f services/rag/Dockerfile.phase0 -t lumi-rag-phase0:local services/rag
docker run --rm lumi-rag-phase0:local
```

The image runs tests without mounting the working tree or application database.
Paddle model execution and remote CI still have no execution evidence.

## Repository and environment — PR 0.1

The working branch was `assignment/23001878-vt033-notification-config`. Existing
frontend/Core edits were preserved. The working source is `services/rag/idp` and
`services/rag/parser` as identified by the user. Before fixes, all 57 IDP Python
files matched `services/rag/idp.zip` byte for byte. No Parser ZIP was supplied in
this directory. The 53 current Parser Python files were fingerprinted instead.
The architecture report and pasted Phase 0 task were read before implementation.

Python 3.12.14 on Windows AMD64 was used in `services/rag/.venv`. `pip check`
reports no broken requirements. Versions are pinned in
`services/rag/requirements-phase0.lock.txt`. PyMuPDF, Pillow, NumPy, OpenCV,
pypdf, PDFium and pdfplumber were installed. PyMuPDF 2.1 transitively installed
layout/ONNX packages. No OCR or generation model weights were downloaded.
Poppler 26.09.0 was installed locally under the ignored venv. The first completed
native baseline used the matching Poppler already present in the external
RAGFlow runtime. Subsequent regression uses the venv copy.

Dependency groups are native PDF readers/renderers, image processing, optional
OCR/model engines, and pytest/tooling. The machine-readable dependency inventory
contains every absolute import root and its importers. Some legacy Parser imports
refer to the external RAGFlow host (`deepdoc`, `rag`, `common`, etc.). Those host
packages are outside the isolated PDF-engine smoke coverage. Native PDF engine
imports and execution succeeded without loading the legacy parser exports.

PaddleOCR/PaddleX, Tesseract/traineddata and the heavy OCR/model lanes are NOT RUN.
Their Python 3.12 compatibility has not been established here. Docker is not used
by this test harness. No RAG image/service deployment configuration was changed.

## API and caller inventory

`api-inventory.json` records 1,165 AST symbols with module and line. The frozen
signature inventory protects `ingest_file`, `digital.process`, `run_pipeline`,
`run_ingestion`, `build_canonical`, `audit_canonical`, `IngestionWorker.__init__`,
`JobRequest.from_dict` and `PdfParsingEngine.extract_source`.

The ingestion API dispatches native documents to digital processing and
marker/image inputs to orchestration. CLI and batch compose rendering and
pipeline calls. The worker dispatches Fast/Hybrid/Quality lanes. Fast calls
`ensure_page_image`; the CLI also calls it for each rendered page. Pipeline
does not itself call this renderer. External callers of `PdfParsingEngine`
were previously found in the supplied RAGFlow host's book parser, PDF work
runtime and source-understanding adapter. This repository's Core/Web has no
caller of that engine. Parser stays in its current namespace and is not wired
into IDP by Phase 0.

## Fixtures and original baseline — PR 0.2

`tests/fixtures/generate.py` creates native, scan, mixed, two-column, table,
formula, figure, Vietnamese, encoding, rotated/CropBox and 20-page PDF fixtures,
plus TXT, Markdown and corrupt PDF. The manifest records hashes, generation,
synthetic usage rights, page counts and independently specified geometry.
The encoding fixture alone does not prove extraction of genuine broken-font
PUA glyphs. The crop regression injects a bad native block while rendering a
real controlled PDF region. No real textbook benchmark or large-file benchmark
is represented by these synthetic fixtures.

`tests/golden/source.json` froze all 110 source hashes before production fixes.
`signatures.json` and 38 output/error cases were captured before those fixes.
The first harness run exposed a temporary asset-path normalization failure and
the four intended B1/P2 failures. Output paths were normalized while retaining
asset identity, coordinates, block order, content and evidence. All original
source hashes were verified unchanged before that baseline recapture.

The Parser snapshot serializer initially raised on immutable mappingproxy
fields. After B1/P2 edits, the serializer was corrected and Parser snapshots
were supplemented from the byte-identical, unchanged Parser source, verified
against the pre-fix hashes. **The complete successful Parser serialization was
therefore captured after the IDP edits**, not before every bugfix. This is an
explicit limitation against the task's strict capture-order acceptance gate.
The completed golden has 34 successful outputs and four expected errors
(digital scan without OCR, and three corrupt-file paths). Parser error class
is captured, but its nested diagnostic code is not yet serialized.

Golden regression measures compatibility. Fixture expected properties and the
controlled red-region assertion provide independent checks. Snapshots do not
certify OCR accuracy or semantic correctness. Baseline refresh is explicit and
refuses overwrite by default. The environment-completion flag requires exact
original source hashes and must not be used to accept a changed implementation.

## Crop correction — PR 0.3

`digital._recover_bad_blocks` previously interpreted PDF points as image pixels.
It now uses actual image dimensions, the current PDF page rectangle and its
rotation matrix. The production call supplies the source PDF. Padding remains
six pixels after transformation. Nonfinite, inverted, empty and out-of-frame
boxes are rejected or clamped. Pages without bad text return before OCR setup.
The renderer and canonical schema are unchanged.

The regression renders a PDF with a known red region and verifies the center of
the actual crop, with an OCR boundary double. Tests cover 144 DPI, 600 DPI with
an 800-pixel cap, 90-degree rotation, edge/outside/inverted boxes and ordinary
text. CropBox is present in golden coverage, but a dedicated bad-block recovery
assertion combining CropBox and rotation has not yet been run. B1 tests failed
on the original source and pass after the fix. Unrelated golden output matches.

## PDF hash reuse — PR 0.4

`ensure_page_image` accepts an optional keyword-only current-job digest. Existing
four-argument calls still compute their own digest. The provenance shape and
cache key remain identical. Fast passes its existing job hash and retains its
end-of-job source-integrity check. CLI computes one digest for rendering and
checks source integrity before pipeline dispatch. Independent jobs still hash
their current source. No path-only or process-global hash cache is introduced.

The instrumented five-page test observed six source hashes before the fix
(one caller hash plus five redundant page hashes), and one afterward. A real
Poppler test renders three pages, resumes all three with byte-identical output,
and observes one source hash. A second document and a changed source path get
independent fingerprints. These are observed call counts, not a throughput
benchmark. Fast/CLI have constant extra integrity checks per job, so the claim
is removal of per-page hashing, not exactly one total read in every lane.

Review patches against the original ZIP are `pr-0.3.patch` and `pr-0.4.patch`.
PR 0.1 adds the lock, test configuration, inventory and CI workflow. PR 0.2 adds
fixture generation, fixtures, frozen hashes/signatures, golden outputs and
regression tests. Rollback the two production fixes by reviewing and reversing
their corresponding patches. No commit, push or GitHub PR was created.

## Validation and remaining gates

The final full run has **53 PASS, 1 SKIP, 2 XFAIL, 0 FAIL, 0 XPASS**. The SKIP is
real Fast OCR without Tesseract. Strict XFAILs record IDP-B2's point/pixel bbox
inconsistency and PARSER-W1's spanning-table reading order. Both were observed
with current code and are intentionally deferred by the Phase 0 task. The W1
test uses the real PDF engine, and unexpected exception types do not count as
its expected assertion failure. Canonical v1 golden and public signature tests
pass. CLI help for ingestion, digital, CLI, batch and worker passes.

Earlier successful runs had 43 PASS, then 53 PASS and 1 SKIP. The expanded final
suite is run twice before delivery. `compileall` and `pip check` are additional
checks. Model OCR, actual worker jobs, full batch jobs, Tesseract OCR output,
Linux and remote CI remain NOT RUN. No performance percentage is claimed.
During final harness lint cleanup, narrowing the snapshot exception handler
omitted IDP's `InputError`, causing two corrupt-input golden tests to fail.
Adding that explicit exception type restored the expected failures-as-data
contract. The corrected run passed. PyMuPDF 2.1 emits a `fitz` deprecation
FutureWarning. That warning remains visible in test output.

PR 0.1 is PARTIAL for unavailable OCR backends. PR 0.2 is PARTIAL for missing
real OCR golden and the Parser capture-order limitation. PR 0.3 and PR 0.4
targeted regressions PASS. The overall strict Phase 0 acceptance gate remains
PARTIAL. Phase 1 components, a unified router, schema v2 and legacy deletion
were not implemented.

## Reproduce

From the repository root on Windows, create the isolated environment and install
the lock with Python 3.12. Install Poppler 26.09.0, then run
`services/rag/.venv/Scripts/python.exe -m pytest -c services/rag/pytest.ini services/rag/tests -q`.
The conftest discovers Poppler below `.venv/poppler/*/Library/bin`, or uses PATH.
For focused verification add `-m "unit or contract or golden"`.

On Linux use `python3.12 -m venv services/rag/.venv`, install the same lock, and
run `.venv/bin/python` with the same pytest arguments. Poppler 26.09.0 must be
on PATH for exact engine/provenance golden comparisons. Installing a different
Poppler version can change evidence hashes and is an environment difference to
review, not grounds for overwriting golden. Linux instructions are unverified.
Fixture regeneration requires a Unicode Arial or DejaVu Sans font. Existing
committed fixtures do not require regenerating that font-dependent content.
