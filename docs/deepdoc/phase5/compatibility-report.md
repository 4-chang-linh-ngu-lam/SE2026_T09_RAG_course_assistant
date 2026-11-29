# Compatibility and cleanup

The `idp/runtime` module owns the new worker/cache/model-session integration. Changes outside it are confined to the existing unified PDF service, evidence serde, advanced backend adapter, new persistent Marker worker and Phase5 tests/environment. No Core/public HTTP API, permission, database schema of another service or business rule changed.

- Original Parser and original IDP production sources are protected by `test_parser_source_and_idp_production_unchanged`.
- Historical golden/test expectations are unchanged. Two strict historical XFAILs remain: IDP-B2 geometry unit mismatch and PARSER-W1 spanning table behavior. XFAIL does not mean fixed.
- Canonical v1 remains the default request output. Explicit v2 is supported for unified PDFs, with existing `to_v1` compatibility and publication gating.
- Non-PDF TXT/MD/DOCX/image regression exercises existing readers. DOCX still requires Pandoc. Installing its Python binding globally changed the original TXT fallback behavior and caused two historical golden failures in an exploratory run. The Phase5 image therefore isolates `pypandoc` in `/opt/deepdoc-docx`; DOCX is tested with that interpreter, while full core regression retains the original dependency profile. No reader or golden was changed. Real legacy binary DOC corpus is not available; antiword presence alone is not a passing DOC extraction test.
- Page scoping retains complete L1 native evidence but excludes unselected pages from publication. Native extraction is not skipped by the page scope.
- RAG integration uses the existing Canonical publication iterator, real chunker and BM25 harness with a mandatory current-access callback. No new production index or unauthorized private-chat access is introduced.

Measured cleanup/optimization replaces per-page Tesseract construction with one backend per document, uses one lazy Marker model session per job, and memoizes an immutable serde type registry. It does not delete either architecture or route non-PDF formats through a new parser. Bytes/roundtrip/source-hash and backend-invocation tests guard these changes. `source-changes.json` separates this phase's three changed and14 new Python files from independent concurrent native/table work. `after-source.json` records the complete tested image, including other edits already present at capture time.

Unrelated frontend/Core/worktree changes were not included in this task. No commit or push was made. Baseline Git HEAD is only an identifier: this repository already contained uncommitted/untracked Phase0–4 work when Phase5 began.
