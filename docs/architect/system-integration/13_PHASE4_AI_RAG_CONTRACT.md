# Phase 4 — Contract tích hợp AI/RAG

**Trạng thái:** Contract phía Lumi được chốt theo Service JWT và API hiện hữu; AI implementation trên `origin/feat/rag-ai-core-web` chưa wire-compatible. Không merge branch AI. Không dùng `X-Service-Key` hoặc shared HS256 secret thay Service JWT cho service-to-service API.

**Remote AI revision đã review:** `4d71c93a9dcc9f86531eefc586e1fbcebc34f228`.

## Identity và quyền

| Caller → owner | JWT audience | Scope | Caller allowlist | Contract |
|---|---|---|---|---|
| Browser → AI Tutor qua BFF | User bearer JWT | User permission hiện hành | AI phải xác minh bằng Core CORE-10 | AI gọi Core class authorization cho `use_ai_tutor`, `read_own_history`, `read_document_source`; lịch sử chỉ owner đọc. BFF không thêm service credential. |
| AI → Core identity | `core` | `core:auth:introspect` | `ai` | `POST /internal/v1/auth/introspect`, body `{access_token}`; Core trả active identity `{active,sub,roles,school_id}`. AI không tự verify HS256/shared secret. |
| AI → Core class authorization | `core` | `core:check_access` | `ai` | `POST /internal/v1/authorization/check`, body `{user_id,resource_type:"class",resource_id,action}`; response `{allowed:boolean}`. Service fail/error => fail closed. |
| AI → Document RAG scope | `document` | `document:rag_scope:read` | `ai` | `GET /internal/v1/classrooms/{classroom_id}/rag-scope`; response `{classroom_id,documents:[{document_id,version_id,index_ref}]}`. |
| AI hoặc Learning → Document validation | `document` | `document:rag_scope:validate` | `ai`, `learning` | `POST /internal/v1/rag-scope/validate`, body `{classroom_id,documents:[{document_id,version_id,index_ref}]}`; response `{valid,invalid_documents}`. `valid=false` is a denial. |
| AI → Document job-scoped file | `document` | `document:file:read` | `ai` | `GET /internal/v1/versions/{version_id}/file` and `X-Ingestion-Job-ID` bound to current `PROCESSING` ingestion job. File identity and active document status are checked by Document. |
| AI → Learning D6 | `learning` | `learning:assessment-policy:check` | `ai` | `POST /internal/v1/assessment-policy/check`, body `{user_id,classroom_id,action:"AI_TUTOR"}`; response `{policy,reason}`. Only explicit `ALLOW` can proceed. Active official attempt returns `BLOCK`; auth/Core/DB/response verification failure also blocks. Check before processing and before response. |
| Document → AI ingestion | `ai` | `ai:ingestion:submit` | `document` | `POST /internal/v1/ingestion-jobs` with `Idempotency-Key` and `{local_job_id,document_id,version_id,file_url,file_headers}`. |
| Document → AI ingestion status | `ai` | `ai:ingestion:status` | `document` | `GET /internal/v1/ingestion-jobs/{remote_job_id}?local_job_id={uuid}`; strict response `{job_id,local_job_id,document_id,version_id,status,index_ref,index_ready,error_code}`. |
| Learning → AI question generation | `ai` | `ai:question-generation:submit` / `ai:question-generation:status` | `learning` | Durable submit/status contract below. Learning owns local job and teacher review. |
| Learning → AI essay grading | `ai` | `ai:grading:submit` / `ai:grading:status` | `learning` | Durable submit/status contract below. Learning owns official grades; AI is advisory only. |

Learning Service JWT issuance defaults now include audiences `document` and `ai`, and only the listed scopes. A valid key/trust entry is still required at deployment. Document allows caller `learning` only on read/validate RAG-scope routes; Learning cannot read job-scoped binary files. AI must trust the configured Core, Document and Learning issuers, audience, scopes and key IDs before enabling HTTP mode.

## Durable Learning job contract for AI

For both job types, Learning sends `POST` with `Authorization: Bearer <ServiceJWT>`, `Idempotency-Key: <local job UUID>`, `X-Correlation-ID: <uuid>` and a body containing the existing Learning request fields plus `job_id` (the same stable local UUID). The endpoint path identifies the job type. AI returns `202 {ai_job_id}`. Poll uses `GET /internal/v1/question-generation-jobs/{ai_job_id}` or `GET /internal/v1/grading-jobs/{ai_job_id}` and returns `{ai_job_id,status,result,error_code}`. Allowed states are `ACCEPTED`, `PROCESSING`, `SUCCEEDED`, `FAILED`. This request/response DTO is the accepted-Learning contract candidate for AI owner implementation; remote AI currently has no matching internal handlers.

Question-generation payload contains the current Learning request fields and current Document refs `{document_id,version_id,index_ref}`. If a source is requested, every generated question must provide `source_refs` within that request scope. Learning checks the refs with Document before submit, before storing the successful remote result, and again before teacher approval. Teacher review remains mandatory.

Candidate input validation currently accepts `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE` with difficulty `biet|hieu|van_dung`. Unsupported question types/difficulty receive 422 before Learning or AI creates a durable job. `SHORT_ESSAY` generation and any alternative difficulty mapping remain owner-decision blockers; manual Learning essay authoring/grading is not disabled.

Essay-grading payload contains `attempt_id`, `classroom_id`, `requested_by`, rubric, essay item IDs and saved answers. A successful result contains suggestions keyed by requested item IDs and `teacher_confirmation_required:true`. AI never writes Learning grades; only the teacher can apply a suggestion through existing grade APIs.

Learning uses the local AI job UUID as the idempotency key on every submit retry. Network timeout, malformed 2xx acknowledgement, 429 or 5xx is an unknown/retryable outcome: keep the local job identity and poll/re-submit with the same key; never mint a second key. A response identity mismatch or payload conflict does not become success. Remote `SUCCEEDED` is not stored until result schema and current source scope pass. AI `FAILED` maps to local terminal failure; teacher correction/retry policy remains within Learning's existing job contract.

## Public Tutor API via Gateway/BFF

| Method/path | Audience | Contract |
|---|---|---|
| `GET /api/v1/classes/{class_id}/tutor/conversations?limit=` | User JWT | Owner's conversation summaries only. |
| `POST /api/v1/classes/{class_id}/tutor/conversations` | User JWT | `{title,default_mode?}` → `201 {id}`; server performs Core authorization, current Document scope and D6 before accepting. |
| `GET /api/v1/tutor/conversations/{conversation_id}/messages?limit=` | User JWT | Owner history only; AI revalidates current grant and masks revoked source text. |
| `POST /api/v1/tutor/conversations/{conversation_id}/messages` | User JWT | `{operation?,mode?,text?,retry_of_message_id?}` → SSE. AI checks session, class permission, Document sources and D6 before accept; repeats session/permission/source checks before persistence and before emitting completion. |
| `POST /api/v1/tutor/conversations/{conversation_id}/messages/{message_id}/stop` | User JWT | Owner-only stop; `{stopped:boolean}`. |
| `GET/PUT /api/v1/classes/{class_id}/tutor/config` | User JWT | Assigned teacher only. Uses AI TutorConfig fields/version (`expected_version`); the existing Lumi free-text teacher instruction form is not wire-compatible and remains unavailable until UI/schema migration is accepted. |

The BFF forwards user Authorization and browser Origin controls, never service keys. SSE is passed through without buffering. Unconfigured AI origin or upstream failure returns unavailable; no Testing/mock fallback in Production.

## Failure, timeout and source revocation

- JWT missing/invalid => `401`; valid JWT with wrong audience, scope or caller => `403`; missing trust/config or dependency verification outage => `503`.
- D6 `BLOCK` => deny before generation and before final response. D6 timeout, invalid identity or malformed response is not `ALLOW`.
- Document missing grant/version/index ref or validation `valid=false` => reject source operation. Revalidate every citation against current Document state before persistence/response; no cached grant may authorize output.
- Request timeout/connection loss after a durable submit is an unknown outcome. Reuse the same idempotency key and remote job identity. No automatic new execution or fake success.
- AI `409` for Document ingestion remains in Document's durable reconciliation hold. Only verified remote reconciliation may release it; this contract does not add a release API.
- For AI-side corpus incompatibility, the candidate adds Document-owned recovery submit/status routes `POST/GET /internal/v1/versions/{version_id}/index-rebuilds[/{job_id}]` with scopes `document:index:rebuild` and `document:index:rebuild:status`, caller `ai`. AI sends a stable recovery UUID and expected current `index_ref`; Document verifies the active stored version and an active grant, then creates/reuses a Document `IngestionJob`. That job uses the existing job-scoped file endpoint and worker. Document's existing completion path publishes the new `index_ref`; AI marks recovery `SUCCEEDED` only after the matching local corpus passes compatibility checks. This is a narrow local contract proposal; owner confirmation, PostgreSQL concurrency/restart, and cross-service acceptance remain pending.
- User-facing routes return safe service error envelopes and correlation IDs; never return credentials or private document content in errors/logs.

## Implementation status

Current Core CORE-10/CORE-04, Document Service JWT file/scope validation endpoints, Learning D6 and local durable Learning AI jobs exist. This branch adds the Learning→AI HTTP adapter/job polling, Learning→Document source adapter, service trust scopes, and BFF/browser Tutor routes. Remote AI HEAD `4d71c93` still uses `X-Service-Key` for internal Learning/Document calls and does not implement this durable Learning job/Document ingestion-status contract. Until AI owner updates it and tests the above contract, real AI remains **BLOCKED**; `LEARNING_AI_MODE=mock` remains Testing-only.
