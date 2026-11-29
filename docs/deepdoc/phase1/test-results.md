# Execution and compatibility results

Executed locally on 2026-11-17. Historical golden files were not refreshed.

| Run | Observed result |
|---|---|
| Docker baseline before edits | 57 passed, 2 strict XFAIL, 9.85s |
| PR 1.1 targeted Windows | 17 passed |
| PR 1.2 targeted Windows | 45 passed |
| PR 1.3 initial targeted Windows | 52 passed |
| Final Windows full suite | 109 passed, 1 skipped, 2 strict XFAIL, 30.27s |
| Final Docker full suite | 113 passed, 2 strict XFAIL, no skips, 20.62s |
| compileall IDP | Passed |
| Ruff new modules/tests | Passed |
| pip check | No broken requirements |

Final Phase 1 coverage is 56 passing tests. Windows skips the existing real
Tesseract test; Linux has three additional OCR golden cases and runs Tesseract.
Raw final output is retained in adjacent phase1-*.log files. The existing fitz
deprecation warning is visible. Timings are execution observations, not benchmarks.

| Test case | Original Parser | Integrated Parser | Result |
|---|---|---|---|
| Native PDF | 2 text observations | Same complete final record | PASS |
| Multi-page PDF | 20 pages, 40 text observations | Same complete final record | PASS |
| Scan PDF with image | 1 figure, no native text | Same final record; OCR_REQUIRED preview | PASS |
| Scan with figure extraction unavailable | Legacy raises no-content error | Valid empty intermediate, preserved image facts and diagnostic | PASS |
| Mixed PDF | 2 pages, 2 text observations, 1 figure | Same final record and page facts | PASS |
| Supplemental mixed | 4 pages: native, scan, native+image, blank | Same final record, 4 text observations and 2 figures | PASS |
| Blank PDF | No-content ValueError | Valid empty intermediate; legacy method still raises | PASS |
| Corrupt PDF | PDF_INVALID admission error | Same error code | PASS |
| Limits/deadline | Byte/page/deadline errors | Same controlled error codes | PASS |
| CropBox/Rotate | Original geometry/output | Same full record at 0/90/180/270 | PASS |
| Resource cleanup | One source owner expected | Real reader/stream/PDFium closed on success, stage error, deadline and cancellation | PASS |
| Subprocess cleanup | Bounded process ownership expected | Real children terminated; pipes/temp input closed on timeout, overflow and cancellation | PASS |

Eleven original fixtures are compared by every dataclass field, including text,
IDs, locations, immutable evidence, manifests, structures, diagnostics, layouts,
reconciliation and gate outcomes. Split API comparisons and supplemental mixed/
rotation cases use the unchanged original engine as an independent implementation
reference. Controlled empty-figure tests exercise the truly empty scan branch.
The existing figure fixture produces no native figure observation; image-only
scan supplies real figure extraction coverage instead.

All 53 original Parser files match the Phase 0 freeze. All 57 existing IDP files
match tests/phase1-idp-source.json, including B1/P2 fixes. The nine frozen public
IDP/Parser signatures and CLI help checks pass through Phase 0 regression.
Repository/service imports and fresh-process extraction load no RAGFlow host or
OCR/model packages. Single-pass instrumentation confirms one extraction/facts/
structure/layout/reconciliation pass and one source admission in the shared path.

IDP-B2 and PARSER-W1 remain strict XFAIL with no XPASS; no marker was changed.
Paddle/models, remote CI and real-book performance/accuracy benchmarks are NOT RUN.
The Phase 0 historical capture-order limitation remains documented, as permitted
by the supplied Phase 1 gate. No production integration or Phase 2 completion is
claimed.
