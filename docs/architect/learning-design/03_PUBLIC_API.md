# Public API — LRN-T03
Prefix /api/v1 mục tiêu, đối chiếu frontend hiện có.
| Method | Path |
|---|---|
| GET POST | /classrooms/{id}/questions |
| GET PATCH DELETE | /questions/{id} |
| GET POST | /questions/{id}/versions |
| GET POST | /classrooms/{id}/assessments |
| GET PATCH DELETE | /assessments/{id} |
| POST | /assessments/{id}/publish, /assessments/{id}/archive |
| GET POST | /classrooms/{id}/assignments |
| GET PATCH | /assignments/{id} |
| POST | /assignments/{id}/publish, /assignments/{id}/close |
| GET POST | /assignments/{id}/attempts |
| POST | /classrooms/{id}/practice-sessions |
| GET | /practice-sessions/{id}, /attempts/{id} |
| PUT | /attempts/{id}/answers/{item_id} |
| POST | /attempts/{id}/submit, /attempts/{id}/grade |
| GET | /attempts/{id}/result |
| PATCH | /grades/{id} |
| GET | /grades/{id}/history |
| POST | /attempts/{id}/publish-result |
| GET | /classrooms/{id}/analytics, /classrooms/{id}/analytics/me, /classrooms/{id}/analytics/students/{uid}, /classrooms/{id}/recommendations/me, /analytics/school |
| POST | /classrooms/{id}/question-generation-jobs, /attempts/{id}/ai-grading-jobs |
| GET | /ai-jobs/{id} |

Analytics contracts:
- `/classrooms/{id}/analytics/students/{uid}`: Lecturer requires current `ANALYTICS_VIEW` for the class and Core `ASSIGNMENT_SUBMIT` for the target Student (ACTIVE membership in that ACTIVE class). Student may request only their own `uid`; Admin cannot read a personal row. Response reuses the personal evidence projection and is class-scoped. Historical assignment roster snapshots are not synthesized; completion remains unavailable when no snapshot exists.
- `/classrooms/{id}/recommendations/me`: Student owner-only. Uses a rolling 30-day window, splits `PRACTICE` from `OFFICIAL`, and reads current persisted `Grade.score` rows (which carry approved corrections). The sample count deduplicates by canonical Question ID and selects the latest completed attempt per question. Practice must be `GRADED` or `PUBLISHED`; official results must be `PUBLISHED`. Fewer than 3 distinct questions for a topic/source returns `INSUFFICIENT_DATA` with null score/action. Score percent is `100 * sum(current Grade.score) / sum(AssessmentItem.max_score)` for the latest completed per-question results in that topic/source/window; `<60` is REVIEW, `60–80` REINFORCE (inclusive), and `>80` ADVANCED.
- `/analytics/school`: Admin-only; school scope is revalidated by Core using Service JWT before the class IDs are returned to Learning. Response contains only `as_of`, `class_count`, `attempts`, `published_attempts`, `average_score_10`, and `evidence_status`; it contains no class IDs or person IDs. Completion is omitted because historical assignment-roster snapshots are not yet present in the Learning schema.

Question-generation requests accept `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE`, and `SHORT_ESSAY`; the latter is rejected with `503 SHORT_ESSAY_GENERATION_DISABLED` before durable job creation unless `LEARNING_AI_SHORT_ESSAY_GENERATION_ENABLED=true`. Difficulty is exactly `biet`, `hieu`, or `van_dung`; other values are rejected before enqueue. The server gate and AI `AI_LEARNING_SHORT_ESSAY_ENABLED` gate must both be explicitly enabled after owner acceptance.

Question-version DTOs may include optional `difficulty`; when present it is persisted with the immutable version and restricted to `biet`, `hieu`, or `van_dung`. AI-generated question drafts carry the request's accepted difficulty into the Learning draft. The nullable field preserves existing manual authoring behavior when no difficulty is assigned. Generated SHORT_ESSAY returns `content.prompt`, nullable `answer_key` (must be null), and a teacher-editable `rubric.text`; it does not define scoring points or weighted rubric policy. The draft remains under the existing explicit teacher review/PRIMARY publication workflow.
Kế thừa error envelope, pagination, status/request ID DOC-T03. Actor từ verified JWT, Core membership + local resource authorization. Student DTO không answer_key/rubric bí mật/điểm chưa công bố. Autosave revision conflict 409; async job 202; DTO/OpenAPI chi tiết sau discovery. Practice session mapping và reopening endpoint cần chốt.
