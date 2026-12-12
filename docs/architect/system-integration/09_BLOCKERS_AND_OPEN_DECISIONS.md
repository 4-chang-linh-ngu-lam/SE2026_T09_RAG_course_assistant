# Blockers và open decisions
| ID | Vấn đề | Owner đề xuất | Gate |
|---|---|---|---|
| B01 | DOC-01/02 PostgreSQL migration, ACL/concurrency và storage-volume restart verification bị chặn bởi SERVER-01; local engineering đã accepted | TL | Testing verification |
| B02 | Core ID/schema/migration/RBAC và frontend routes thực tế | TL | contract freeze |
| B03 | Provision Service JWT keys/trust maps, approve rotation runbook and migrate callers to shared `lumi-service-auth` | TL + service owners | real integration |
| B04 | Document HTTP AI adapter/mock/worker có local implementation; real AI endpoint, durable acceptance/status schema, index readiness và deletion contract chưa được team AI xác nhận | AI team + TL | DOC-12/13/LRN-14 |
| B05 | D6 nguyên văn, cross-class/streaming/HINT_ONLY | TL + AI | D6 acceptance |
| B06 | Document chặn truy cập ngay qua DELETING/revoke; physical file/index cleanup, durable deletion job, retention và backup erasure vẫn open theo DOC-OD-09 | TL + AI | deletion/activation |
| B07 | Account deletion completion, H1 teacher replacement semantics, retention 14 ngày áp dụng phạm vi nào | TL + all services | deletion acceptance |
| B08 | Learning deadline/late/reopen/rounding/recipient snapshot | TL | Learning implementation liên quan |
| B09 | Notification recipient API, mandatory types, dedup horizon, Document event names | TL | Notification acceptance |
| B10 | QA gốc, workload/SLO, RPO/RTO, VPS real AI sizing | TL + team | system acceptance |
| B11 | RAG-D02 canonical nội bộ deferred | AI/RAG team | AI internal design |
| B12 | CI/test inventory discrepancy và evidence hiện trạng | TL + team | baseline |
| B13 | CORE-10 endpoint/scope/DTO đã có local implementation; runtime Service JWT keys/trust map, Testing verification và rollout consumer chưa xác minh | TL + Core/Identity | Trước khi bật protected Document API ngoài môi trường kiểm thử |
| B14 | Không có malware scanner/quarantine provider được cấu hình; Document upload endpoints cố ý trả 503 khi scanner vắng mặt | TL + Operations | Trước khi nhận upload từ người dùng không tin cậy |
| B15 | RAG hiện là Python library, chưa có AI HTTP service tương thích; proposed Document submit/poll contract chưa được xác nhận | AI team + TL | Trước real AI integration/DOC-12/13 |

Các blocker trên giữ nguyên cho đến khi có evidence/contract tương ứng. Không tự biến mock thành integration pass, không hard-delete/retention cleanup khi DOC-OD-09 còn open.
