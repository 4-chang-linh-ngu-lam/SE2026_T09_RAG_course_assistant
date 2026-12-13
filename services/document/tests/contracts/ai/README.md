# Document → AI contract examples

Payloads Document produces for the AI service. Document's tests check that each file
has exactly the keys the real endpoint or outbox relay produces today
(`tests/test_ai_contract.py`); AI's tests parse the same files with AI's own models
(`services/ai/tests/test_document_contract.py`). Change a file only together with the
code that produces it, and run both services' tests.

The request AI sends to `POST /internal/v1/documents/locate` is owned by AI:
`services/ai/tests/contracts/document/locate_request.json`.
