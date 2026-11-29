# Native dependency and provenance report

AST inspection followed imports inside functions as well as top-level imports,
starting at `parser.pdf.engine`. The transitive closure contains **23 modules**;
all are mapped with edges and SHA-256 in `relocation-manifest.json`. The original
Parser has 53 Python files and still matches the Phase 0 freeze in all 53.

| Area | Selected modules |
|---|---|
| Evidence | source_observation → idp.evidence.contracts |
| Engine/resource | engine, preflight, geometry, analysis, budget |
| Source construction | contracts, evidence |
| Native extractors | text, figure, table, math, math_geometry |
| Glyph | pdf_glyph_backend, pdf_glyph_inspector, pdf_glyph_repair → native.glyph |
| Completion | structures, layout, regions, routing, reconcile, fusion, quality |

The existing `routing` module is region capability routing used by layout; it is
not the proposed unified OCR page Router. `position_tags` is unused by this closure
and was excluded. Legacy `pdf_parser`, non-PDF parser classes, external adapters,
resume modules and their deepdoc/rag/api/common host dependencies were excluded.

Internal imports were mechanically resolved from their original relative package
and changed to explicit `idp.evidence` / `idp.pdf.native` imports. No runtime path
mutation or `parser` import is used by IDP. A fresh subprocess verifies extraction
and finalization without importing Parser, RAGFlow, IDP OCR, Paddle or Torch.

The static graph includes `structures → extractors.table/math → structures`.
This is an existing deferred function-import cycle: structure entry points import
extractors at call time after `_structure_region` exists. It is not a module
initialization cycle. Tests import every integrated module in a fresh service
environment and execute structures. Original lazy layout imports of regions and
routing are retained. No new import-time cycle was introduced.

## Runtime dependencies

Python **3.12+** is required by the existing evidence type-alias syntax. Native
execution requires pypdf (admission/fonts), Poppler pdftotext (text/word geometry),
pypdfium2 with its native library (independent glyph/figure inspection),
pdfplumber/pdfminer (tables) and Pillow (images). The preserved optional vision
describer uses pydantic only when explicitly invoked; the Phase 1 native APIs do
not invoke a vision model. Existing lockfile versions are reused; **no dependency
or model was added** in Phase 1. Tesseract/English/Vietnamese data remain in the
existing Docker image for the Phase 0 OCR regression, not native extraction.

Docker uses Python 3.12 and Poppler 22.12; local Windows uses Python 3.12.14 and
Poppler 26.09. Golden files remain platform-specific. Original/integrated Parser
comparisons execute side by side with identical bytes/configuration in each
environment and compare full serialized records without stripping evidence,
diagnostics, coordinates or gate outcomes. Cross-namespace class identities are
normalized by dataclass field serialization, not by altering contract behavior.

## License and source evidence

All 23 supplied original modules also match SHA-256 of the corresponding files
under `<upstream-ragflow>/deepdoc/parser`. The supplied parent tree
contains an Apache-2.0 LICENSE; its exact text is preserved as
`idp/pdf/native/LICENSE.upstream`. No additional NOTICE file was found in that
tree. Reused source docstrings/headers were retained, and the integration NOTICE
states provenance and changes without inventing a per-file copyright holder.
Third-party library licenses remain separate; this records inspected source
notices and does not claim a wider legal review or change dependency licenses.

`relocation_sha256` records the import-only PR 1.1 state. The final engine,
analysis and preflight have intentional subsequent edits. `result.py` and
`spike.py` are new IDP-owned modules. The review patches record those differences;
the original source hashes remain unchanged and are enforced by tests.
