# AI Owner Handoff — Phase 4 final integration

**Read-only AI branch revision reviewed:** `origin/feat/rag-ai-core-web` at `4d71c93a9dcc9f86531eefc586e1fbcebc34f228`.

AI/RAG remains **BLOCKED** until these contracts are implemented and jointly accepted. This handoff specifies the change required at the AI boundary; it does not authorize merging the AI branch or weakening current service authentication.

## Authentication changes

Replace internal `X-Service-Key`/shared `CORE_JWT_SECRET` HS256 assumptions with the shared RS256 Service JWT verifier.

| Caller | AI verifies | AI outbound caller uses |
|---|---|---|
| Document | issuer/key trust; `aud=ai`; caller `document`; exact `ai:ingestion:submit` or `ai:ingestion:status` scope | AI→Document JWT with `aud=document`, caller `ai`, scopes `document:file:read`, `document:rag_scope:read`, `document:rag_scope:validate` as needed |
| Learning | issuer/key trust; `aud=ai`; caller `learning`; exact generation/grading submit/status scope | AI→Learning D6 JWT with `aud=learning`, caller `ai`, scope `learning:assessment-policy:check` |
| Browser Tutor | Do not reimplement HS256/session validation. Forward user bearer to Core CORE-10 introspection and use current Core CORE-04/class actions | Browser requests continue through BFF with user JWT; no service key reaches browser |

Core contracts in the current branch are `POST /internal/v1/auth/introspect` using `aud=core`, `core:auth:introspect`, and `POST /internal/v1/authorization/check` using `aud=core`, `core:check_access`. The authorization body is `{user_id,resource_type:"class",resource_id,action}` and the response is `{allowed:boolean}`. Verify issuer, audience, expiry, scope, caller and rotated key ID; dependency failure is never an allow.

## Document source and ingestion changes

The current AI client asks Document for `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id=...`, configured locate and `/canonical` via `X-Service-Key`. Those routes/DTOs do not match Document in this branch.

Use these current Document operations:

- `GET /internal/v1/classrooms/{classroom_id}/rag-scope` with `aud=document`, caller `ai`, `document:rag_scope:read`; response `{classroom_id,documents:[{document_id,version_id,index_ref}]}`.
- `POST /internal/v1/rag-scope/validate` with `aud=document`, caller `ai`, `document:rag_scope:validate`; body `{classroom_id,documents:[{document_id,version_id,index_ref}]}`, response `{valid,invalid_documents}`.
- `GET /internal/v1/versions/{version_id}/file` with `aud=document`, caller `ai`, `document:file:read`, and `X-Ingestion-Job-ID` tied to the currently PROCESSING Document job. The streaming response includes the stored content and `X-Content-SHA256`.
- locate/canonical is not available under the active-grant branch's configured paths. Do not invent a successful location. Agree a route/DTO with Document owner before calling it; until then citation location/source validation must fail closed or remain unavailable.

Document sends `POST /internal/v1/ingestion-jobs` with body `{local_job_id,document_id,version_id,file_url,file_headers}` and stable `Idempotency-Key`; polling is `GET /internal/v1/ingestion-jobs/{remote_job_id}?local_job_id={uuid}`. Strict response: `{job_id,local_job_id,document_id,version_id,status,index_ref,index_ready,error_code}`. AI branch must implement these endpoints or agree an adapter, not rely on the legacy indexing route. A 409/unknown submit outcome must preserve key and execution identity. No release from Document's durable reconciliation hold without a verified remote-state response.

Acceptance: cross-class and revoked grants denied; file requires the active job header; hash and all local/version identities match; grant revalidated before retrieval and again before response; restart, timeout, unknown submit and same-key retry do not create a second execution; 409 does not fake success.

## Learning D6 and durable jobs

The current AI caller uses `GET` active-assessment and `POST` quiz-export with `X-Service-Key`. Replace it with:

- D6: `POST /internal/v1/assessment-policy/check`, JWT audience `learning`, scope `learning:assessment-policy:check`, caller `ai`, body `{user_id,classroom_id,action:"AI_TUTOR"}`, response `{policy,reason}`. Only `policy:"ALLOW"` proceeds. `BLOCK`, unknown/malformed response, invalid JWT and Core/Learning timeout all deny.
- Question generation submit: `POST /internal/v1/question-generation-jobs`; JWT audience `ai`, scope `ai:question-generation:submit`, caller `learning`; header `Idempotency-Key` is the stable local Learning job UUID; request body is the existing Learning generation payload plus `job_id` equal to that UUID. Return `202 {ai_job_id}`.
- Question generation status: `GET /internal/v1/question-generation-jobs/{ai_job_id}`; scope `ai:question-generation:status`.
- Essay grading submit/status: same pattern at `/internal/v1/grading-jobs` and `/internal/v1/grading-jobs/{ai_job_id}`, with `ai:grading:submit` and `ai:grading:status` scopes.
- Poll DTO is `{ai_job_id,status,result,error_code}`, status in `ACCEPTED|PROCESSING|SUCCEEDED|FAILED`. Successful generation result requires `{questions:[...],review_required:true}`. Successful essay result requires `{suggestions:[{item_id,score,feedback}],teacher_confirmation_required:true}`. Learning validates results, scopes and owner again; AI never writes Learning DB/official grades. These AI job endpoints do not exist at remote HEAD `4d71c93` and need an AI owner implementation/contract sign-off.

The Learning caller retries an unknown submit using the same local job/idempotency key; it does not create a second ID. `409` is a key/payload conflict, not success. `429`/5xx/timeout are retryable unknown outcomes. Permanent input/identity errors fail the local job with a safe code.

The current AI branch's quiz job routes are public teacher routes, not this internal durable Learning contract; `quiz-export` cannot be treated as an equivalent Learning endpoint without an agreed DTO and idempotency implementation.

## Tutor public API and SSE

The existing AI public paths are routed by Lumi BFF with user bearer JWT: class conversation list/create, owner message history, message SSE, stop and class Tutor config. BFF does not accept or forward `X-Service-Key`. AI must use Core CORE-10 for session validation and Core current class actions (`use_ai_tutor`, `read_own_history`, `read_document_source`); enforce owner/class isolation on every history/message/stop call. D6 must be checked before processing and before persistence/SSE completion. Document grants are revalidated before persisting/emitting citations. SSE errors before `start` remain HTTP errors; after `start`, terminal events are FAILED/STOPPED without leaking unchecked content.

The existing teacher instruction text UI does not map to the remote AI TutorConfig fields (`allow_general_knowledge`, reveal policy, guidance level, word limit/version). AI owner + Learning/UI owner must agree a public DTO/migration before enabling that editor; the live adapter must not translate free text into unrelated policy fields.

## Required AI acceptance tests

1. JWT wrong issuer/audience/scope, expiry, unknown key, caller mismatch and key rotation all fail closed; legacy `X-Service-Key` and shared HS256 are not accepted on internal routes.
2. CORE-10 inactive/locked/unavailable and CORE-04 class denial block Tutor; D6 active attempt returns BLOCK; D6 timeout/invalid body blocks.
3. Document source cross-class, inactive/revoked version, stale index ref, job/file mismatch, hash mismatch and locate failure return no source-backed answer.
4. Grant revocation during retrieval is rechecked before persistence and before SSE completion; revoked quotes/citations are removed.
5. Job submit/status DTOs correlate local/remote IDs, stable idempotency survives worker restart, same-key duplicate returns same job, changed payload returns 409, timeout/unknown outcome never creates a new key.
6. Tutor SSE covers pre-start errors, cancellation/stop, stale authorization, dependency outage and no mock/fixture fallback outside Testing.
7. Quiz export requires explicit teacher review and stable idempotency receipt; Learning still controls final publication/grading.

## Owners and open decisions

- **AI owner:** implement JWT verifier/issuer, Learning durable job endpoints, Document ingestion/status compatibility, Tutor Core/Document revalidation, D6 POST client and aligned DTOs; report deployed commit and test evidence.
- **Core owner:** provision trust keys/issuer IDs and confirm CORE-10/CORE-04 service caller registration/rotation.
- **Document owner:** confirm RAG-scope/source locator contract and grant revalidation behavior; provision Learning/AI trusted keys.
- **Learning owner:** maintain D6/job endpoints, validate remote result and source snapshots, prevent AI from publishing grades/questions.
- **TL + owners:** accept TutorConfig mapping, locate/canonical DTO and ingestion conflict/reconciliation semantics. Until signed off, those capabilities remain BLOCKED.
