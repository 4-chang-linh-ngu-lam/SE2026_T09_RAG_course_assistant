# Chunking stage

This package is the first extracted stage after IDP. It converts canonical
UTF-8 Markdown/plain text into a deterministic parent/child chunk bundle while
preserving source spans, hierarchy, protected blocks, and retrieval flags.

The implementation currently has the same behavior as the prototype in
`tools/idp`. The prototype remains in place as the parity reference until the
remaining RAG stages are extracted. Do not optimize the algorithm and the
extraction in the same change: a parity failure must identify a packaging or
dependency difference, not a simultaneous behavior change.

Run the focused parity test from the repository root:

```powershell
$env:PYTHONPATH = "$PWD/tools"
python -m pytest services/rag/tests/test_chunking_parity.py -q
```

The test compares the complete deterministic bundle for representative
education-document shapes (hierarchy, long Vietnamese text/units, protected
math/table/code blocks, and plain text). It intentionally uses `Utf8Budget` so
the check does not depend on an optional tokenizer installation.
