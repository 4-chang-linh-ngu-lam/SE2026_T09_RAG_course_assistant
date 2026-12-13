# AI RAG pipeline — proposed ownership and execution flow

**Status:** PROPOSED, phase packages extracted; chưa thay đổi API/schema runtime<br>
**Phạm vi:** AI Service và các công cụ đánh giá RAG<br>
**Căn cứ:** `TASK-018-ai-service-rag-tutor.md`, `ARCHITECTURE.md`,
`BUSINESS_RULES.md`, `QUALITY_ATTRIBUTES.md`

## Quyết định chính

`services/rag/idp` chỉ sở hữu ingestion và xuất bản tài liệu chuẩn hóa. Nó nhận
file, phát hiện loại tài liệu, đọc text/OCR, giữ layout/formula/table/figure,
kiểm tra chất lượng và tạo source-bound canonical export. IDP không sở hữu
embedding, vector index, BM25, fusion, reranking, context packing hay generation.

Toàn bộ RAG implementation hiện nên nằm dưới **`services/rag/`** để có một
bounded codebase và một bộ contract xuyên suốt các phase. `idp` là stage
ingestion đầu tiên; các stage còn lại là sibling packages dưới cùng root. Đây
không phải là quyết định tạo thêm microservice: theo ADR-001, conversation/Tutor
và retrieval/index metadata thuộc AI Service. Khi AI Service được triển khai,
nó sẽ gọi hoặc nhúng RAG package này theo contract đã duyệt. Endpoint, DB schema,
queue và vector store vẫn phải review ở TASK-018 trước khi chốt.

`tools/idp` hiện là bộ prototype và benchmark standalone. Tên thư mục gây nhầm
lẫn vì nó chứa cả chunking, embedding, retrieval và generation. Không import
`tools/idp` vào service runtime. Trong giai đoạn chuyển tiếp, giữ nó như reference
để chạy parity test; code production mới sẽ được tách dần sang `services/rag`
và benchmark sang `tools/rag_eval`.

Hiện đã tách code các phase RAG vào `services/rag`: `chunking`, `embedding`,
`indexing`, `search`, `retrieval`, `packing`, `generation`, `citations` và
orchestrator `pipeline.py`. Đây là mechanical extraction có parity test, chưa
phải là quality promotion hay production sign-off. `contracts/` mới là skeleton;
không tự suy diễn thành endpoint/schema runtime.

## Cây code mục tiêu

```text
services/rag/idp/                         # ingestion; hiện có
├── input/ documents/ ocr/ structured/ validation/ orchestration/
└── export/                               # canonical source package, khi contract được duyệt

services/rag/                             # RAG bounded codebase; one deployable owner later
├── idp/                                  # ingestion; hiện có
├── contracts/                            # versioned stage contracts, no DB access
├── chunking/                             # structure-first parent/child chunks
├── embedding/                            # dense/sparse input construction
├── indexing/                             # immutable generations and promotion
├── search/                               # dense, sparse/BM25, structural recall
├── retrieval/                            # query plan, fusion, rerank, authorization
├── packing/                              # parent/neighbor expansion and token budget
├── generation/                           # local model adapters and answer contract
├── citations/                            # source span validation and rendering
└── evaluation/                           # offline stage adapters only, if kept local

services/ai/                              # AI Service boundary from TASK-018
└── app/                                  # conversation/Tutor API; consumes services/rag

tools/rag_eval/                           # offline evaluation only
├── datasets/                             # public/approved benchmark adapters
├── stage_metrics/                        # chunk, index, retrieval, packing, generation
├── ablations/                            # frozen-input experiments
└── reports/                              # reports and evidence; no runtime imports
```

Một phase không nhất thiết là một microservice. Đây là các package có contract
riêng trong `services/rag`; AI Service mới là boundary deployable theo ADR-001. IDP
và AI giao tiếp qua versioned document export/event, không import repository nội
bộ của nhau và không truy cập bảng của nhau.

## Contract giữa các phase

Các contract dưới đây là logical contracts để tách trách nhiệm; tên field và API
vật lý chỉ chốt sau review TASK-018.

| Contract | Producer | Consumer | Điều phải giữ |
|---|---|---|---|
| Canonical source package | IDP | AI indexing | `document_version_id`, source hash, ordered blocks, exact source spans, section path, block kind, quality/review flags; không chứa grant quyết định quyền |
| Chunk record | indexing/chunking | embedding + sparse index | `chunk_id`, `parent_id`, source version, own span, section path, kind, `body_text`, `index_text`, eligibility, chunking version |
| Index row | embedding/stores | retrieval | chunk ID, source version, index generation, embedding identity/input hash, dense vector và/hoặc sparse terms |
| Search candidate | retrieval/candidates | fusion/rerank | chunk ID, source version, arm/rank/score, generation, current authorized scope; không thay source text bằng summary |
| Evidence pack | context | generation/citations | ordered source records, exact spans, parent/neighbor reasons, token accounting, held/dropped reasons, authorization snapshot |
| Answer contract | generation | citations/conversation | status, original claims, citation IDs, trace/version; claim text không bị citation validator viết lại |

Mọi artifact dẫn xuất bind vào `document_version_id`, source hash, component
version và index generation. Không overwrite generation đang active. Bản mới chỉ
được promote sau khi build/eval pass; lỗi build giữ generation cũ phục vụ query.

## Hai pipeline tách biệt

### A. Offline indexing/build pipeline

```text
Document version ready
  -> current source/grant metadata snapshot for indexing job
  -> IDP canonical export quality gate
  -> structure parser / document AST
  -> parent-child chunk planner
  -> exact source-span + budget validation
  -> build dense embedding rows and sparse/BM25 fields in parallel
  -> write immutable index generation
  -> stage-specific evaluation and integrity audit
  -> atomic promotion of generation
```

Chi tiết:

1. Document Service/IDP xác nhận phiên bản xử lý thành công. Nếu export thiếu
   source span, formula/table payload hoặc quality gate thất bại, không index âm
   thầm phần còn lại như một tài liệu hoàn chỉnh.
2. Chunking parse cấu trúc trước: document → section → parent → child. Child dài
   được cắt theo câu/clause/token budget nhưng giữ parent, section path và exact
   source spans. Tables, equations và figure descriptions là typed units; không
   trộn chúng vào prose bằng một heuristic chung.
3. Tạo hai view: `body_text` để trích dẫn/đọc và `index_text` có breadcrumb/path,
   normalization hoặc contextual prefix để tìm kiếm. `index_text` không được thay
   thế nguồn.
4. Embed dense bằng model đã khóa identity; đồng thời xây sparse/BM25 fields.
   Mỗi row ghi input hash và tokenizer/model identity. Thay model hoặc chunking
   version tạo generation mới.
5. Chạy gate riêng cho từng khâu: source/chunk coverage, budget fit, vector-row
   conservation, retrieval Recall@k/MRR/nDCG trên frozen queries, rồi mới publish.
   Không lấy một điểm generation để suy ngược tất cả phase.

### B. Online query/answer pipeline

```text
request + conversation context
  -> Core action/class access + Document active-grant check
  -> preserve raw query; bounded query planning/decomposition
  -> parallel dense + BM25/sparse + structural/metadata recall
  -> candidate union + RRF/weighted fusion
  -> bounded rerank (cross-encoder or late interaction)
  -> parent/neighbor expansion and exact token-budget packing
  -> local generator with answer/citation schema
  -> source-span + citation validation; optional semantic review
  -> fresh authorization recheck
  -> answer, citations and stage trace
```

Quyền được kiểm trước retrieval, không sau generation. Khi Core hoặc Document
không xác minh được grant, trả fail closed. Khi quyền bị thu hồi trong lúc chạy,
discard toàn bộ context/answer; không trả cache cũ có source đã mất quyền.

Query planner giữ raw query và chỉ tạo số lượng subquery bounded cho cấu trúc rõ
ràng (ví dụ so sánh A/B hoặc nhiều facet). Không route cứng theo môn học ngay từ
đầu; metadata môn/khối/chương có thể làm filter/boost, còn recall chung vẫn tồn
tại. Subject-specific route chỉ được thêm khi ablation trên bộ câu hỏi cho thấy
lợi ích ổn định.

Mỗi candidate giữ provenance của arm đã tìm thấy nó. RRF hợp nhất rank, không
cộng trực tiếp cosine với BM25. Reranker chỉ nhìn bounded head của candidate pool;
nó không thể tìm lại tài liệu đã bị search bỏ sót. Context packer giữ seed hit,
mở parent/neighbor trong cùng source unit khi còn budget, và báo mọi phần bị
held/dropped. Generator không được tự tạo citation ID.

Đường thử nghiệm `PlannedEvidenceRetriever` bổ sung contract `EvidencePlan` ở
retrieval-only boundary: mỗi need có query, trạng thái required và dependency;
original query vẫn là fallback. Packer của đường này giữ item ưu tiên cho từng
required need trước khi thêm record tùy chọn, báo rõ need chưa được cấp phát do
budget và không gọi đó là semantic answerability. Planner, authorization và
bounded rerank vẫn dùng contract hiện có; `always_plan` và coverage packing đều
opt-in, chưa thay đường `RagPipeline` mặc định. `max_concurrent_needs` mặc định
là một; khi lớn hơn một, chỉ các initial needs độc lập chạy song song có giới
hạn, authorization được tuần tự hóa và thứ tự kết quả không đổi, còn follow-up
vẫn tuần tự. Khi `always_plan` bật, follow-up
có structured resolutions: answer trung gian phải xuất hiện trong evidence được
chỉ định, còn `query_uses` gắn query với resolution bằng index thay vì bắt lặp
nguyên văn answer. Muốn rerank toàn
bộ bounded candidate union, giữ `rerank_limit=fusion_limit` và đo thêm latency
thay vì tạo score mới hoặc trộn score không cùng thang.

## Vì sao đây là pattern production phổ biến

Các hệ thống search/RAG lớn tách indexing khỏi query serving, chạy lexical và
vector retrieval song song, hợp nhất bằng RRF rồi rerank một candidate head. Azure
AI Search mô tả đúng flow này: full-text/BM25 và vector chạy song song, RRF merge,
sau đó semantic ranker rerank tập kết quả đầu vào; semantic ranker không chạy lại
trên toàn corpus nên không sửa được search miss. Xem [Hybrid Search overview](https://learn.microsoft.com/en-us/azure/search/hybrid-search-overview),
[Semantic ranker](https://learn.microsoft.com/en-us/azure/search/semantic-search-overview)
và [retrieval architecture](https://learn.microsoft.com/en-us/Azure/architecture/ai-ml/guide/rag/rag-information-retrieval).

Khi câu hỏi phức tạp, query planning/decomposition tạo các subquery bounded, chạy
song song rồi merge references; đó là pattern agentic retrieval, không phải để
mọi câu hỏi đều qua một router môn học. Xem [agentic retrieval workflow](https://learn.microsoft.com/en-us/azure/search/agentic-retrieval-overview).

Đây cũng giải thích thứ tự triển khai: trước hết phải chứng minh candidate recall,
sau đó mới đánh giá rerank/packing/generation. Reranker hay model mạnh hơn không
thể bù cho evidence không lọt vào candidate pool.

## Thứ tự triển khai trong repo

1. **Contract/skeleton:** tạo package boundaries cho `services/rag` và bộ contract
   test; chưa tạo endpoint hoặc DB schema mới. Chốt grant snapshot, document
   version và index-generation identity với owners của Document/Core.
2. **Chunking:** trích logic structure-first từ prototype sang
   `services/rag/chunking`, chạy parity với `tools/idp` trên các tài liệu text đã
   chuẩn bị. Gate: source conservation,
   parent-child integrity, budget fit, long-section diagnostics.
3. **Embedding/index:** thêm immutable generation, dense + sparse row contract,
   checksum/reload test và atomic promotion. Gate: index coverage và reproducible
   vector inputs.
4. **Search/fusion:** dense cosine + BM25/sparse + metadata/structure arms; RRF
   baseline trước, không rerank. Gate: Recall@1/5/10, MRR, nDCG, per-subject and
   per-document-type breakdown.
5. **Context packing:** parent/neighbor expansion, token preflight bằng tokenizer
   generator, evidence retention và dropped-context counters. Packer nhận
   callback dựng prompt và đếm token; nó không import generation schema. Gate:
   packing loss không làm giảm complete-evidence rate.
6. **Rerank:** bounded cross-encoder/ColBERT-style late interaction sau khi search
   baseline có candidate recall; gate bằng paired wins/losses và latency p95.
7. **Generation/citations:** local model, answer contract, exact source mapping,
   refusal. Gate riêng answer completeness, citation precision, groundedness và
   unsupported-claim acceptance; verifier là opt-in cho tới khi không làm mất
   coverage.
8. **Service integration:** đưa `services/rag` vào AI Service; conversation/private chat, Core+Document grant,
   revoke/archived/assessment policy, tracing, load/fault/contract tests. Chỉ sau
   bước này mới gọi là AI Service feature thay vì standalone RAG reference.

## Mapping prototype hiện tại

Các module dưới đây đang ở `tools/idp` để benchmark, không phải target runtime:

| Phase đích | Prototype hiện tại | Đích sau extraction |
|---|---|---|
| Chunking | `chunking.py`, `hierarchy.py`, `chunk_views.py`, `chunk_relations.py`, `chunk_boundaries.py`, `token_budget.py` | `services/rag/chunking/` (đã tách, parity) |
| Embedding/index | `text_embedding.py`, `bge_embedding.py`, `embedding_store.py`, `rag_corpus.py` | `services/rag/embedding/`, `indexing/` (indexing trả artifact; retrieval dựng retriever) |
| Search/retrieval | `retrieval_plan.py`, `retrieval.py`, `retrieval_lexical.py`, `retrieval_fusion.py`, `retrieval_diversity.py`, `retrieval_probes.py` | `services/rag/search/`, `retrieval/` (đã tách) |
| Packing | `retrieval_context.py`, `passage_context.py`, `neighbor_context.py`, `semantic_packing.py`, `continuation_context.py` | `services/rag/packing/` (đã tách) |
| Generation | `rag_generation.py`, `rag_answer.py`, `answer_contract.py`, `vi_mrc_reader.py` | `services/rag/generation/` (đã tách) |
| Citation/review | `source_quotes.py`, `quote_alignment.py`, `claim_verification.py`, `span_verification.py`, `verified_rag.py` | `services/rag/citations/`, `retrieval/verified_rag.py` (đã tách) |
| Evaluation | `rag_metrics.py`, `public_benchmark_eval.py`, `rag_baseline_eval.py`, `chunking_eval.py`, `TEXT_*` reports | `tools/rag_eval/` |

Không chuyển `documents/`, `ocr/`, `structured/`, `input/` của IDP sang AI.
AI chỉ nhận canonical export/event đã được IDP xác nhận. Không chuyển benchmark
vào request path.

`services/rag/generation/vi_mrc_reader.py` is an opt-in non-commercial
extractive reader adapter for a caller-provided local `vi-mrc-large` checkpoint
and optional adapted QA head. It does not download or store model weights in
the repository and binds selected answer offsets back to source spans. The
pipeline may perform bounded lexical/date recovery only over currently
authorized sources after an MRC abstention; recovery still requires a positive
reader margin or a checked relative-year relation. The benchmark score remains
an experiment result, not production sign-off.

## Điều kiện chuyển phase

Mỗi phase phải có report riêng và frozen input. Không dùng “pipeline end-to-end
chạy được” làm bằng chứng chất lượng. Chuyển phase khi:

- contract/integrity tests pass;
- metric của phase không giảm so với baseline trên development và fresh set;
- có paired wins/losses, latency và failure denominator;
- lỗi upstream/downstream được tách riêng;
- artifact/version/hash có thể replay;
- quyền hiện hành và source provenance không bị bỏ qua;
- chưa có bằng chứng thì giữ phase ở experimental, không đổi default.

Đây là quy trình phù hợp với QAS-06: tối thiểu 100 câu hỏi để nghiệm thu RAG,
nhưng phải báo riêng citation, groundedness, refusal và quyền truy cập; không
gộp thành một điểm “RAG accuracy”.
