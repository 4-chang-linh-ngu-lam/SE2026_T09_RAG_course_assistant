# RAG Engine — Thiết kế kiến trúc chi tiết (DESIGN)

**Mã tài liệu:** `LUMI-LLD-RAG-001` · **Trạng thái:** `IMPLEMENTED — CODE GROUNDED (QAS-06 trên GGUF thật còn mở; đã đồng bộ code quyết định 2026-12-13)` · **Cập nhật:** `2026-12-16` (đồng bộ encoder/reranker/adapter HTTP với code, deadline embedding, OpenRouter `data_collection: deny`; trước đó `2026-12-13`: `GD-02`, `GD-06`, `D2`, `B7`)
**Phạm vi code:** `services/rag/` (engine dùng chung) và điểm tích hợp trong `services/ai/app/` (Tutor, Indexing, Quiz).
**Nguồn chuẩn:** [BUSINESS_RULES.md](../../BUSINESS_RULES.md) (`B6`, `B7`, `C1–C6`, `D1`, `D2`, `D5`, `D6`, `E5`, `F3`, `H4`, `H5`), [ADR-001](../ADR-001.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [QUALITY_ATTRIBUTES.md](../QUALITY_ATTRIBUTES.md) (`QAS-01`, `QAS-06`, `QAS-10`), [AI DESIGN](../ai/DESIGN.md).

> Tài liệu này mô tả **cách engine đang chạy trong code**. Nó không định nghĩa Business Rule hay endpoint mới. Tài liệu chỉ mô tả hành vi đã có; nó không phải bằng chứng đã đạt KPI. Số liệu chất lượng phải lấy từ benchmark được chạy lại (xem §12).

---

## Mục lục

1. [Tổng quan và ranh giới](#1-tổng-quan-và-ranh-giới)
2. [Luồng dữ liệu end-to-end](#2-luồng-dữ-liệu-end-to-end)
3. [Tầng 1 — IDP và Canonical v1 (`idp/`)](#3-tầng-1--idp-và-canonical-v1-idp)
4. [Tầng 2 — Chiếu Canonical sang Markdown (`indexing/canonical_text.py`)](#4-tầng-2--chiếu-canonical-sang-markdown)
5. [Tầng 3 — Chunking cấu trúc (`chunking/`)](#5-tầng-3--chunking-cấu-trúc-chunking)
6. [Tầng 4 — Embedding và corpus bất biến (`embedding/`, `indexing/`)](#6-tầng-4--embedding-và-corpus-bất-biến)
7. [Tầng 5 — Truy hồi lai có lọc quyền (`search/`, `retrieval/`)](#7-tầng-5--truy-hồi-lai-có-lọc-quyền)
8. [Tầng 6 — Đóng gói ngữ cảnh (`packing/`)](#8-tầng-6--đóng-gói-ngữ-cảnh-packing)
9. [Tầng 7 — Sinh có căn cứ (`generation/`)](#9-tầng-7--sinh-có-căn-cứ-generation)
10. [Trích dẫn: quote-enum, sentence-ID, định vị và che nguồn](#10-trích-dẫn)
11. [Orchestration một lượt Tutor trong `services/ai`](#11-orchestration-một-lượt-tutor-trong-servicesai)
12. [Cấu hình, phiên bản, kiểm thử và việc còn mở](#12-cấu-hình-phiên-bản-kiểm-thử-và-việc-còn-mở)

---

## 1. Tổng quan và ranh giới

### 1.1 Vai trò

`services/rag` là **thư viện engine**, không phải microservice. Nó không có endpoint, không có database và không gọi Core, Document hay Learning. Nó cung cấp:

| Chức năng | Gói | Bên gọi |
|---|---|---|
| Phân tích tài liệu → Canonical v1 | `idp/` | `services/document` (worker IDP) |
| Chiếu Canonical → Markdown, chunk, embedding, bundle | `indexing/`, `chunking/`, `embedding/` | `services/ai` (module `indexing`) |
| Truy hồi lai (dense + BM25 + cấu trúc), rerank, đóng gói ngữ cảnh | `search/`, `retrieval/`, `packing/` | `services/ai` (module `tutor`, `quiz`) |
| Sinh có căn cứ (Tutor QA, Step-by-step, Quiz, judge) | `generation/` | `services/ai` |
| Ràng buộc trích dẫn với nguồn | `citations/`, `generation/contracts/` | `generation/`, `services/ai` |

Code engine được import với tiền tố `rag.*` (đặt `services` vào `PYTHONPATH`). IDP được import trực tiếp là `idp.*` từ `services/rag`. Image AI đóng gói kèm `services/rag` (build context `./services`).

### 1.2 Phân chia trách nhiệm (ai làm gì)

```mermaid
flowchart LR
  subgraph Document["services/document"]
    DU[Upload / Version] --> DW[IDP worker]
    DW -->|idp.ingest.ingest_file| CAN[(canonical.json)]
    CAN --> OB[outbox: document.version.published]
    LOC[/internal/v1/documents/locate/]
    AG[/active-grants/]
  end
  subgraph AI["services/ai"]
    IB[indexing/builder.py] -->|build_corpus| IDX[(AI_INDEX_ROOT/&lt;generation_id&gt;)]
    TG[tutor/generation.py] -->|TextRetriever.retrieve| IDX
    TG -->|GroundedTaskPipeline| LLM[[llama.cpp / OpenAI-compatible]]
    TG -->|locate_citations| LOC
    TG -->|scope| AG
    QZ[quiz/service.py] -->|run_job| LLM
  end
  OB -->|POST .../index/build| IB
  IB -->|GET /canonical| CAN
```

| Mối quan tâm | Engine (`services/rag`) | Service (`services/ai`) |
|---|---|---|
| Xác thực, quyền lớp, `ACTIVE` (H5) | Không | `common/auth.py`, `common/class_access.py` qua Core |
| Grant tài liệu hiện hành (B6/B7) | Nhận callback `authorize` và **kiểm lại sau khi truy hồi** | Lấy `active-grants` từ Document, fail closed |
| Khóa kiểm tra chính thức (D6) | Không | `require_tutor_available` gọi Learning |
| Chính sách sư phạm (C1–C6) | `TutorConfig`, router intent, `guidance_only`, ẩn kế hoạch lời giải | Lưu `ai.tutor_configs`, áp vào từng lượt |
| Vị trí trang/slide của trích dẫn | Chỉ trả `source_spans` (offset ký tự) | `locate_citations` → Document `/locate` |
| Che trích dẫn của nguồn bị thu hồi (H4) | `render.mask_revoked` | Kiểm grant lúc mở lịch sử |
| Lưu trữ, log | Chỉ tạo provenance dạng hash | Lưu `ai.generation_provenance`; không log nguyên văn (E5/F3) |

**Nguyên tắc thiết kế xuyên suốt:**

- **Fail closed.** Không xác minh được quyền hoặc bằng chứng thì không trả nội dung. Trả `insufficient_evidence` là kết quả hợp lệ.
- **Bằng chứng trước, model sau.** Model chỉ được chọn trích dẫn trong tập quote có thật của evidence (ràng buộc bằng grammar/enum). Model không tự viết tên tài liệu hay số trang.
- **Bất biến và có phiên bản.** Mỗi tầng có hằng số phiên bản (`*_VERSION`) và hash. Bundle index không bao giờ bị sửa tại chỗ. Muốn đổi thì dựng generation mới rồi đổi con trỏ (QAS-10).
- **Không trộn thang điểm.** Điểm dense, BM25 và reranker không cộng với nhau. Các arm được hợp nhất theo thứ hạng (RRF). Nếu reranker lỗi thì giữ nguyên thứ tự RRF và gắn cờ.

---

## 2. Luồng dữ liệu end-to-end

```mermaid
flowchart TB
  A[PDF / DOCX / PPTX / XLSX / TXT] --> B[IDP L0–L4<br/>idp.ingest.ingest_file]
  B --> C[Canonical v1<br/>idp-canonical-1 + publish_decision]
  C --> D[canonical_to_markdown<br/>Equation/Table/Heading projection]
  D --> E[chunk_text format=canonical<br/>idp-text-chunking-12<br/>parents + children ≤ 384 tok]
  E --> F[HttpEmbeddingEncoder.encode<br/>bge-m3 qua /v1/embeddings → 1024-d L2]
  F --> G[(Corpus bundle<br/>idp-text-rag-corpus-1<br/>manifest + SHA-256)]
  G --> H[load_retriever → TextRetriever]
  Q[Câu hỏi học sinh] --> R[condense / route / expand]
  R --> S[make_plan<br/>idp-text-search-plan-5]
  H --> T
  S --> T[4 arms: dense, lexical, structure, section<br/>RRF k=60]
  T --> U[HttpCrossEncoderReranker top-20<br/>chỉ khi AI_RERANKER_MODE=http]
  U --> V[seeds ≤ 8 + related unit<br/>expand_context neighbors ≤ 2048 tok]
  V --> W[fit_quotable_evidence]
  W --> X[GroundedTaskPipeline<br/>pack → grammar → generate → validate → verify]
  X --> Y[claims + citations source_spans]
  Y --> Z[locate_citations → page/slide<br/>mask nguồn thu hồi]
```

Có hai đường phục vụ:

1. **Đường index (chuẩn):** document version đã có corpus `READY` trong `ai.indexed_document_versions`. Truy hồi chạy qua `TextRetriever`.
2. **Đường canonical fallback:** chưa có corpus, corpus cũ (lệch `chunking_version` hoặc encoder), hoặc chưa cấu hình embedding. Lúc đó AI xếp hạng trực tiếp trên bản ghi canonical bằng BM25 nội bộ (`tutor/canonical_fallback.py`). Tutor và Quiz vẫn chạy, không trả `503`.

---

## 3. Tầng 1 — IDP và Canonical v1 (`idp/`)

### 3.1 Điểm vào và nguyên tắc

- Điểm vào công khai: `idp.ingest.ingest_file()` (kèm CLI `python -m idp.ingest`).
- Bộ điều phối: `AdaptiveHybridOrchestrator` (`idp/pipeline/orchestrator.py`), `PIPELINE_VERSION = "idp-adaptive-hybrid-1.0"`.
- Nguyên tắc **Native-first, CPU-first, GPU-on-demand**. Text layer có sẵn thì dùng ngay. Chỉ vùng khó (công thức, bảng không kẻ, chữ hỏng, độ tin cậy thấp) mới được đẩy sang model thị giác.

### 3.2 Năm cấp xử lý

| Cấp | Việc | Công nghệ | Thiết bị | Module |
|---|---|---|---|---|
| L0 | Kiểm tra đầu vào, profile, parse native | PyMuPDF (PDF), Pandoc + OMML (DOCX), openpyxl / python-pptx, text | CPU | `input/validation.py`, `input/profiler.py`, `backends/native/*` |
| L1 | OCR nhanh | Tesseract + tiền xử lý OpenCV (deskew, CLAHE) | CPU | `backends/text_ocr.py`, `processing/preprocess.py` |
| L2 | Bố cục và lưới bảng | `PP-DocLayoutV3`, OpenCV phát hiện bảng kẻ/panel | CPU/GPU | `backends/layout.py`, `processing/table.py` |
| L3 | Nhận dạng chọn lọc bằng VLM | `PaddleOCR-VL 1.6 GGUF` qua `llama.cpp` loopback | GPU (theo yêu cầu) | `backends/vision_ocr.py`, `serving/client.py` |
| L4 | Đối chiếu, dựng Canonical, cổng xuất bản | Cross-read, `audit_canonical`, `stamp_publish_decisions` | CPU | `evidence/cross_read.py`, `evidence/vl_fusion.py`, `canonical/*`, `validation/quality_gate.py` |

### 3.3 Định tuyến hai mức

- **Theo trang** (`pipeline/page_router.py`): profile trang trước khi render (`input/profiler.py`) rồi gán một trong `SKIP_BLANK`, `NATIVE_PURE`, `NATIVE_ADAPTIVE`, `SCAN_FAST_OCR`, `SCAN_LAYOUT_HYBRID`.
- **Theo vùng** (`pipeline/region_router.py`): block native sạch hoặc có độ tin cậy ≥ 0.85 thì dừng sớm trên CPU. Bảng kẻ thử OpenCV + Tesseract (`GridTableReader`) trước. Công thức, bảng không đều, chữ hỏng và vùng tin cậy thấp được đẩy vào hàng đợi GPU có giới hạn (`pipeline/scheduler.py`). Trang native có dấu hiệu rủi ro được nâng cấp qua `pipeline/native_escalation.py`.
- **Tối ưu:** `PageRenderCache` render trang khi cần, dùng chung crop và giải phóng ảnh giữa các batch. `ModelPool` giữ model ấm. `DocumentRegistry` (SQLite) cache theo fingerprint.

### 3.4 Xử lý nội dung đặc thù

| Nội dung | Module | Ghi chú |
|---|---|---|
| Công thức | `processing/formula.py` | Dựng lại TeX từ hình học text layer (chỉ số trên/dưới, `\frac`, font OMX). VLM chỉ dùng cho vùng không khôi phục được. |
| Bảng | `processing/table.py` | HTML/GFM, `table_cells`, phát hiện header. Bảng kẻ dùng OpenCV, bảng khó dùng VLM. |
| Hình | `processing/figure.py`, `processing/vector_figure.py` | `visual_evidence`, caption. Ảnh không index; chỉ chú thích và chữ in trong hình (`visual_labels`) được chiếu (xem Phép chiếu). **Nguồn hình:** (1) ảnh nhúng của PDF/Office; (2) **hình vẽ vector của PDF số** (đồ thị, hình học, mũi tên bảng biến thiên): gom các path chạm nhau, nhận cụm có nét chéo/cong ≥ 25% độ dài nét và trải ≥ 30% cụm theo cả hai chiều, cạnh ≥ 60 pt, không phải khung/kẻ/lưới bảng, không phủ > 80% trang, không nằm ở dải đầu/cuối trang, không phải hộp chữ (≥ 6 từ bên trong), trang > 4000 path thì bỏ qua. Không có file ảnh: Document cắt PDF theo bbox. Dòng chữ ngắn (≤ 12 ký tự, hoặc ≤ 4 ký tự sát mép, trừ phương án `A.`/`B)`) trong hình thành `visual_labels` của hình, không còn là chữ thân bài; (3) layout detector cho trang OCR. Trang PDF số đi OCR chỉ vì lớp chữ hỏng (`garbled_text_layer`) vẫn giữ hình (1)(2) từ trích native (`graft_native_figures`); dòng OCR nằm trong hình thành nhãn (với ảnh nhúng thì mọi dòng trong ảnh). **Hình trang trí** (`figure_kind=decorative`): ảnh nhúng lặp ở ≥ 3 trang (logo, banner) hoặc nằm trong dải 6% đầu/cuối trang; lớp layout `header_image`/`footer_image`/`seal`. Không dùng luật diện tích < 2% của `figure_kind()` vì hình bài tập thường nhỏ. **Ảnh không phải hình (DOCX):** ảnh xem trước của đối tượng OLE `ProgID="Equation.*"` (MathType, Equation Editor; nhận biết chắc chắn từ `document.xml` + `.rels`) và ảnh trong câu cao ≤ 0.4 in không thành `Picture`: tại đúng chỗ trong câu đặt marker `⟦Phần tài liệu chưa dùng được: công thức⟧` (hoặc `ký hiệu dạng ảnh`), khối giữ ảnh trong `asset_paths` và cờ `FORMULA_IMAGE_NOT_READ`/`INLINE_PICTURE_NOT_READ` mức `info` (không giữ khối; QA báo phần thiếu qua `unavailable_parts`). OLE phương trình không còn tính vào `DOCX_UNSUPPORTED_PARTS` (trước đây làm cả tài liệu MathType bị giữ). Chưa đọc chữ từ ảnh công thức (bước nhận dạng công thức tiếp theo). |
| Thứ tự đọc | `processing/reading_order.py` | Chèn block theo cột và chồng lấn ngang. |
| Câu hỏi/bài tập | `canonical/questions.py` | Nhận diện cấu trúc bài tập trong Canonical. |
| Đối chiếu hai lần đọc | `evidence/cross_read.py`, `evidence/vl_fusion.py`, `evidence/recovery.py` | So bản OCR với VLM hoặc native. Đồng thuận thì gắn mã `OCR_DUAL_READ_AGREED` / `FORMULA_AGREED`. Bất đồng thì giữ (held). |

### 3.5 Hợp đồng Canonical v1

`CANONICAL_VERSION = "idp-canonical-1"` (`validation/quality_gate.py`). Mỗi tài liệu gồm `pages[] → blocks[]`. Mỗi block có:

- `block_type` (`Text`, `SectionHeader`, `ListGroup`, `Caption`, `Equation`, `Table`, `Figure`, …), `text` / `markdown` / `table_html`, `bbox`, `page`, `heading_level`.
- `provenance` (parser, backend, revision model), `confidence`, `flags` (mã rủi ro).
- Cờ xuất bản `held` và `hold_reasons`. Mức xác minh lấy từ `VERIFICATION_TIERS = ("none", "scored", "verified", "trusted")`.
- Ở mức tài liệu: `source_sha256` và `publish_decision` (`idp-publish-decision-1`).


### 3.6 Cổng xuất bản (Quality Gate)

`audit_canonical` và `stamp_publish_decisions` trong `validation/quality_gate.py`:

- Chính sách `PUBLISH_POLICIES = {"page", "block"}`, mặc định `block`. Chỉ block có vấn đề bị giữ, không giữ cả trang.
- Lý do giữ đến từ các nhóm mã: `MATH_REVIEW_CODES`, `FIGURE_REVIEW_CODES`, `LAYOUT_REVIEW_CODES`, `PAGE_TEXT_RISK_CODES`, `REGION_LOSS_CODES`, `RECOVERY_GAP_CODES`, `STRUCTURED_GAP_CODES`. Cross-read có thể gỡ một số mã (`CROSS_READ_RESOLVES`).
- Vùng chưa phiên âm được giữ bằng **placeholder gap** (`canonical/schema.py: materialize_region_gaps`). Projection biến mỗi chuỗi gap/block bị giữ liên tiếp thành một marker `⟦Phần tài liệu chưa dùng được: bảng, đoạn văn⟧`: không trích dẫn được (`citations/source_quotes.py` coi là ranh giới câu), được báo cho model qua `unavailable_parts` (sentence-ID) và chỉ dẫn prompt QA, nên câu trả lời đưa phần đó vào `missing_parts` thay vì bịa.
- Block bị giữ vẫn nằm trong Canonical để người duyệt xem (`validation/review.py`, `review_queue.jsonl`), nhưng **không vào chỉ mục** cho tới khi chủ tài liệu duyệt (`review_approved`, Document `POST …/approve-blocks` hoặc `accept` kèm duyệt).
- `validation/content_checks.py` kiểm nội dung, `validation/calibration.py` hiệu chỉnh độ tin cậy.

---

## 4. Tầng 2 — Chiếu Canonical sang Markdown

`indexing/canonical_text.canonical_to_markdown(artifact)` là **nguồn đầu vào duy nhất** của chunker trong sản phẩm. Hàm trả `(full_text, page_ranges)`. Implementation nằm ở `idp/canonical/projection.py` và được **cả AI lẫn Document** load theo đường dẫn (một file, không còn bản sao). `PROJECTION_VERSION` (`idp-canonical-projection-4`) được ghi vào manifest corpus (`projection_version`); `corpus_is_compatible(..., projection_version=)` coi corpus khác phiên bản là lỗi thời → rebuild.

| Block | Cách chiếu |
|---|---|
| `Equation` | Dùng `markdown` nếu đó là công thức display có delimiter (`$$\n…\n$$`, `\[…\]`, `\begin{align}…\end{align}`). |
| `Table` | Dùng `markdown` dạng GFM, hoặc đổi HTML sang GFM; `rowspan`/`colspan` được tách ra mọi ô bị gộp, nhiều hàng `<th>` đầu bảng gộp thành một header (`Nhóm / Cột`). Bảng lồng giữ `text`. |
| `SectionHeader` / `Title` | Theo `heading_level` / `level`. `Title` là cấp 1, mặc định `##`. |
| `Picture` / `PictureGroup` / `Diagram` / `Chart` | Hình không có văn bản riêng nên không tự sinh chữ. Chỉ **chú thích có thật trong tài liệu** được chiếu, tại vị trí hình và **mang `block_id`/`bbox` của hình** (nên trích dẫn trỏ được tới hình, Document phục vụ ảnh). Nguồn chú thích, theo thứ tự: (1) `caption` IDP đã gắn cho hình, chỉ khi tìm thấy khối mà IDP chép nó ra (`caption_block_order` hoặc trùng chữ; khối đó được gộp, không chiếu hai lần; nếu khối đó bị giữ thì không chiếu gì) hoặc khi nó là chú thích có số; (2) `text` của hình nếu là chú thích có số (`Hình 2.3. …`, `Đồ thị 1`, `Sơ đồ`, `Biểu đồ`, `Figure`); (3) khối liền kề: khối `Caption` bất kỳ (≤ 200 ký tự, trừ chú thích bảng `Bảng …`) hoặc khối `Text` là chú thích có số; ưu tiên khối ngay sau, trừ khi khối sau đứng ngay trước một hình khác. Hình trang trí (`figure_kind=decorative`), nhỏ hơn 40 pt, bị loại/giữ (`held`), hoặc không có bbox lẫn ảnh đã lưu thì không nhận chú thích. Mục `page_ranges` của chú thích có thêm `figure_caption: true` và `figure_label` (vd. `hình 2.3`). **Chữ in trong hình** (`visual_labels`, từ lớp chữ PDF hoặc dòng OCR đã qua cổng, kể cả hình không có chú thích) được chiếu thành một mục riêng ngay sau chú thích, mang `block_id` của hình và `figure_text: true`: các nhãn khác nhau nối bằng ` · `, tối đa 40 nhãn/400 ký tự, bỏ khi tổng < 4 ký tự chữ-số. Nhãn do lượt OCR riêng của layout detector đọc (`source=layout_figure`, chưa qua cổng) không chiếu. Mô tả máy (`description`, `visual_facts`) không bao giờ được chiếu (C7: kết quả đọc từ hình không thành trích dẫn nguyên văn). Hình không có chú thích và không có nhãn không thêm chữ nào (`idp-canonical-projection-4`). |
| Liên kết chữ → hình (chỉ metadata) | Mục `page_ranges` của khối thân bài có `figure_refs: [block_id…]` khi chữ nhắc tới hình: nhãn (`xem Hình 2.3`) trỏ tới hình mang nhãn đó ở trang gần nhất trong ±3 trang (hai hình cách đều thì không liên kết, vì SGK đánh số lại theo chương); cụm chỉ định (`đồ thị như hình bên`, `quan sát hình vẽ`, `dựa vào hình trên`) trỏ tới hình nội dung cách tối đa 8 khối trên cùng trang (DOCX là một "trang" nên cửa sổ này quan trọng): khi cả chữ lẫn hình có bbox thì lấy hình gần nhất theo hình học, không thì hình kế tiếp, không có thì hình ngay trước. Nhãn trùng trên cùng trang thì lấy hình gần khối nhất. Đây là cách bài tập SGK gắn với hình không chú thích. Liên kết không đổi văn bản chiếu (offset giữ nguyên). |
| Khác | `text`. |

Biểu đồ trong PPTX được IDP L0 đọc từ dữ liệu lưu trong tệp (`python-pptx`): tiêu đề biểu đồ nguyên văn (khối `Text`, chỉ khi biểu đồ có tiêu đề; không dùng tên shape nội bộ như `Chart 3`) và một khối `Table` chính xác (hạng mục × chuỗi; XY giữ giá trị x), tối đa 200 hạng mục × 12 chuỗi (vượt thì cắt và gắn `TABLE_TRUNCATED`); không đọc được thì giữ cờ `CHART_NOT_EXTRACTED`. Không dùng model và không ước lượng giá trị.

`page_ranges` ánh xạ offset ký tự về trang. Khi gọi với `include_block=True`, kết quả có thêm `block_id` và `bbox`. Document service dùng **chính file đó** để định vị trích dẫn (`document/app/modules/versions/projection.py`). Test parity `document/tests/test_canonical_projection_parity.py` bảo đảm hai bên khớp offset.

`source_sha256 = sha256(full_text)` là khóa nhận diện nội dung. Builder dựa vào nó để biết có cần dựng lại hay không.

---

## 5. Tầng 3 — Chunking cấu trúc (`chunking/`)

`CHUNKING_VERSION = "idp-text-chunking-12"`. Hàm `chunk_text(text, source_id, counter, format, max_tokens)` trả bundle `{parents, children, report, export_id, source_text_sha256}`. Bundle được kiểm `validate_chunking` mức `full` ngay khi dựng.

Văn bản chiếu từ Canonical được đọc với `format="canonical"`. Projection chỉ ghi heading dạng ATX một dòng, đứng riêng một đoạn, và chép nguyên văn chữ OCR/IDP. Vì vậy ở format này, heading chỉ là đoạn ATX một dòng: không có heading setext, và heading hay dấu `>` không cắt ngang đoạn văn. Một gạch đầu dòng PDF tách thành dòng `-` riêng không biến dòng trên thành heading (trước đây câu đó chỉ còn ở breadcrumb, không nằm trong body của chunk nào). `markdown` giữ quy tắc CommonMark cho đầu vào Markdown thật.

Ngân sách 384 là số token thật khi `AI_EMBEDDING_TOKENIZER_PATH` trỏ tới `tokenizer.json` của model embedding (`compose.ai-models.yaml`). Không đặt thì dùng ước lượng `http-embedding-token-counter-2`, hiệu chỉnh trên 2.659 chunk thật so với tokenizer BGE-M3: trung vị dư ~15%, 5% chunk thiếu quá 10%, tệ nhất 1,75×. Ước lượng cũ thiếu ở 87% chunk, tới 2,6× với bảng LaTeX. Danh tính bộ đếm nằm trong `encoder.identity["token_counter"]`, nên đổi bộ đếm làm corpus cũ thành stale. Chi tiết quy tắc có trong [services/rag/chunking/README.md](../../../../services/rag/chunking/README.md). Phần dưới tóm tắt kiến trúc.

### 5.1 Pipeline

```mermaid
flowchart LR
  T[text] --> P[text_source.parse_text<br/>source blocks]
  P --> H[hierarchy.build_hierarchy<br/>cây heading]
  H --> U[text_units.plan_units<br/>logical parents]
  U --> A[text_atoms<br/>atom công thức/code]
  A --> C[chunking._parent_ranges<br/>children theo ngân sách token]
  C --> R[chunk_relations + chunk_views<br/>search_text, index_body]
  R --> V[validator.validate_chunking]
```

| Bước | Module | Bảo đảm |
|---|---|---|
| Tách block nguồn | `text_source.py` | Bảng, `$$…$$`, `\[…\]`, `\begin{…}`, fence code là block riêng. Delimiter chưa đóng được cô lập và gắn cờ. |
| Cây heading | `hierarchy.py` | `section_id`, `context_path` (breadcrumb). |
| Đơn vị logic | `text_units.py` | Loại đơn vị: `exercise`, `example`, `activity`, `statement` (Định nghĩa, Định lý, Tính chất, Hệ quả, …), `remark` (Chú ý, Nhận xét, Phương pháp giải…), `caption` (`Bảng 2.`), `callout`, `prose`. Lời giải đi cùng bài. Câu "Giải các phương trình sau:" là đề, không phải lời giải. |
| Atom | `text_atoms.py` | Mỗi công thức display hoặc code block là một atom (`content_atoms`) và **không bao giờ bị cắt**, nhưng vẫn ở trong parent logic của nó. |
| Cắt child | `chunking.py`, `chunk_boundaries.py`, `boundary_cost.py`, `token_budget.py` | Greedy mặc định, "gallop" (nhân đôi cửa sổ rồi chia đôi) để không token hóa lại phần còn lại. Không quay về ngắt đoạn nếu phần lấy được nhỏ hơn 1/3 cửa sổ. `cost` còn thử nghiệm. |
| View | `chunk_views.py`, `chunk_relations.py` | `search_text` = breadcrumb + ref đã index + text. `index_body` cho BM25. Bảng giữ ref tới header. |
| Kiểm | `validator.py` | Hai mức `fast` / `full`: span, hash, phân hoạch parent, token thật, không cắt trong atom/inline math/tổ hợp dấu. |

### 5.2 Trường quan trọng cho tầng sau

| Trường | Dùng ở |
|---|---|
| `retrieval_eligible` | Chỉ child đủ điều kiện mới được embed và tìm kiếm. |
| `context_eligible` | Child bị giữ **chỉ vì quá lớn** (công thức/bảng dài nhưng nguồn đầy đủ). Không bao giờ làm seed, nhưng được đóng gói cạnh seed cùng phạm vi. |
| `unit_id`, `unit_label`, `unit_subtype` | Arm `structure` (anchor "bài 3", "định lý 2") và related-unit seeds. |
| `review_flags` | Lý do giữ, đưa vào báo cáo coverage. |
| `source_spans` | `[{source_start, source_end}]`, nền cho mọi trích dẫn. |

---

## 6. Tầng 4 — Embedding và corpus bất biến

### 6.1 Encoder (`embedding/http_embedding.py`)

`HttpEmbeddingEncoder`: gọi API `/v1/embeddings` (NVIDIA NIM, OpenAI, OpenRouter hoặc TEI; mặc định `baai/bge-m3`), pooling `api_l2`, **1024 chiều**, `max_input_tokens` mặc định 512, không có file model cục bộ. Endpoint qua kiểm SSRF (HTTPS trừ host nội bộ một nhãn/localhost, chặn metadata, không theo redirect). Mỗi request thử lại tối đa `max_retries` lần với backoff; circuit breaker thấy một kết quả cho mỗi request. Trong `embedding_deadline(at)`, timeout từng lần thử và mọi lần chờ backoff đều nằm trong thời gian còn lại; hết hạn thì ném `EmbeddingDeadlineExceeded` (một `TimeoutError`) và không tính lỗi cho breaker. Có vector cache trên đĩa cho passage (và cho query nếu bật). `identity` của encoder (adapter, model, endpoint, chiều, pooling, prefix) được ghi vào profile của corpus. Encoder khác thì corpus bị coi là không tương thích.

### 6.2 Dựng corpus (`indexing/rag_corpus.build_corpus`)

`CORPUS_VERSION = "idp-text-rag-corpus-1"`. Các bước:

1. Kiểm đầu vào: `TextDocument` duy nhất, không rỗng, thư mục đích mới hoặc rỗng.
2. `chunk_text(..., max_tokens=384)` cho từng tài liệu. Bundle nào không qua validation thì dừng.
3. Embed `search_text` của các child `retrieval_eligible` (`role="passage"`). Mỗi dòng ghi `embedding_input_sha256` và `input_tokens`.
4. `embedding_store.save_generation` → `embeddings/`, rồi đọc lại `load_generation` để kiểm.
5. Ghi nguyên tử (`atomic_write_bytes`) `sources.json`, `bundles.json`. Ghi `manifest.json` **cuối cùng** với `complete: true`, SHA-256 từng payload, `chunking_version`, `profile_id`, `source_coverage` và `grants_authorization: false`.

Nếu ghi hỏng giữa chừng thì không có manifest hoàn chỉnh, và bundle đó không bao giờ được load.

```text
AI_INDEX_ROOT/<generation_id>/
├── manifest.json            # version, complete, payload_sha256, chunking_version, profile_id, source_coverage
├── sources.json             # [{source_id, text, format}]
├── bundles.json             # chunk bundles (parents, children, report)
└── embeddings/
    ├── manifest.json
    ├── profile.json         # dimension, encoder identity, input_view = child.search_text-1
    └── ...                  # ma trận vector + rows
```

`source_coverage` (`idp-text-index-coverage-1`) đo tỉ lệ ký tự thân bài (không tính khoảng trắng) được index và liệt kê child bị giữ cùng lý do. Báo cáo này **không** chứng nhận độ chính xác OCR hay khả năng trả lời (`certifies_source_accuracy: false`).

### 6.3 Load và tương thích (`retrieval/corpus.py`)

- `load_index_bundle` kiểm version, `complete`, SHA-256 từng payload, số nguồn, `chunking_version` của từng bundle và tính lại `source_coverage`.
- `load_retriever(directory, encoder, reranker, chunk_validation="fast")` dựng `TextRetriever`, rồi đối chiếu `profile_id`, số child và số child eligible với manifest.
- `chunking_is_current` / `corpus_is_compatible` chỉ đọc `manifest.json` và `embeddings/profile.json`, có cache theo `(inode, mtime, size)`. Dùng để kiểm nhanh mỗi request.

### 6.4 Vòng đời generation trong `services/ai` (QAS-10)

`app/modules/indexing/builder.build_and_publish_version`:

1. Lấy Canonical từ Document (`canonical_artifact`), chiếu Markdown, tính `source_sha256`.
2. Nếu bản `READY` hiện tại có cùng SHA **và** `corpus_is_compatible` thì trả `already_ready`.
3. Nếu không, dựng vào `AI_INDEX_ROOT/<uuid4>`. `publish_generation` load thử rồi đổi con trỏ trong transaction, có kiểm `expected_generation_id` để chống ghi đè đồng thời.
4. Lỗi thì xóa thư mục mới và gọi `record_failed_build`. **Bản `READY` cũ vẫn phục vụ.**
5. Thành công thì evict retriever cũ khỏi cache và giữ retriever mới trong `RagRuntime`.
6. Worker xóa thư mục generation không còn được trỏ tới (`collect_unreferenced_generations`) khi nó không đổi trong `AI_INDEX_GC_GRACE_SECONDS` (mặc định 86400) **và** đã không được tham chiếu từ một lượt quét trước cách ít nhất cùng khoảng đó; chu kỳ quét `AI_INDEX_GC_INTERVAL_SECONDS` (600).

Thiếu `AI_INDEX_ROOT` hoặc cấu hình embedding thì version được đánh dấu chưa cấu hình (`skipped_unconfigured`) và Tutor dùng canonical fallback. `active_corpora` bỏ qua corpus cũ và `mark_index_needs_rebuild` để worker dựng lại.

---

## 7. Tầng 5 — Truy hồi lai có lọc quyền

### 7.1 Kế hoạch truy vấn (`search/retrieval_plan.py`)

`PLAN_VERSION = "idp-text-search-plan-5"`. `make_plan(SearchRequest)` tạo:

- `queries` / `raw_queries`: câu hỏi (ghép `context_hint` nếu có). Câu so sánh "so sánh A và B" được **tách** thành nhiều truy vấn (`decompose_comparisons`).
- `anchors`: nhãn cấu trúc như "bài tập 3", "ví dụ 2", "định lý 1.2", nhận cả dạng không dấu.
- `facets`: các khía cạnh phải có bằng chứng. Thiếu facet thì kích hoạt vòng phục hồi.
- **Làm phẳng LaTeX** (`_flatten_latex`): `\frac{a}{b}`, `x_{1}`, `\mathbb{R}`, chữ Hy Lạp, ký tự chỉ số Unicode được đổi thành term tìm kiếm, để câu hỏi gõ `x^2` vẫn khớp nguồn TeX.

`SearchRequest` có `scope_source_ids` (phạm vi cứng) và `focus_source_ids` (chỉ là ưu tiên, thêm arm `focus_*`, không thay recall toàn cục).

### 7.2 Bốn arm truy hồi (`retrieval/retrieval.py: TextRetriever._collect`)

| Arm | Cách tính | Ghi chú |
|---|---|---|
| `dense` | Tích vô hướng vector query (BGE-M3) với ma trận child eligible | Vector query được cache theo `(profile_id, query)` trong `RagRuntime`. |
| `lexical` | `FieldedBM25` (`search/retrieval_lexical.py`) trên `index_body` (trọng số 1), tiêu đề section (0.5), `context_path` (0.25), có bigram | Chuẩn hóa chính tả tiếng Việt (`normalize_vi_orthography`: i/y, vị trí dấu thanh). |
| `lexical_accent_fallback` | BM25 trên chỉ mục **đã bỏ dấu** | Thay arm `lexical` (không thêm phiếu) khi câu hỏi gõ không dấu và chỉ mục bỏ dấu khớp nhiều term hơn rõ rệt. Text, quote và offset vẫn giữ nguyên dấu. |
| `structure` | Khớp anchor với `unit_label` / `context_path` | Ưu tiên bài tập đánh số thật hơn bài học cùng số. Kết quả khớp trực tiếp được đẩy lên đầu. |
| `section` | Độ trùng term chủ đề với tiêu đề section (≥ 40% và ≥ 2 term) | Trọng số fusion thấp (`0.02`), chỉ dùng để phá hòa. |

Các arm tùy chọn (mặc định tắt): `lexical_bridge` (câu hỏi hai bước, `bridge_seeds`), lexical probe (`lexical_probe_limit`), `lexical_folded_boost`.

### 7.3 Hợp nhất, rerank, chọn seed

1. **Fusion** (`search/retrieval_fusion.py`): RRF với `k = 60`, có trọng số theo arm. Lấy `fusion_limit = 40`.
2. **Rerank** (`search/http_reranking.py`): **mặc định tắt** (`AI_RERANKER_MODE=disabled`), khi đó giữ thứ tự RRF. Khi `AI_RERANKER_MODE=http`, `HttpCrossEncoderReranker` (API NIM hoặc chuẩn Jina/Cohere/TEI, cấu hình qua `AI_RERANKER_API_URL`, `AI_RERANKER_MODEL`, `AI_RERANKER_API_FORMAT`, `AI_RERANKER_MAX_TOKENS=512`, `AI_RERANKER_TIMEOUT_SECONDS=8`) chấm `search_text` của top `rerank_limit = 20`. Nếu cặp quá ngân sách token thì thử lại bằng câu hỏi gốc. Nếu lỗi hoặc output không hợp lệ thì giữ thứ tự RRF và gắn cờ `reranker_fallback_rrf`. Quá `soft_deadline_ms = 10000` thì bỏ rerank (`reranker_skipped_soft_deadline`).
3. **Seed**: top `seed_limit = 8`. Có thể dùng MMR (`search/retrieval_diversity.py`). Khi `balance_facets` bật, mỗi facet được bảo đảm có ít nhất một seed hỗ trợ.
4. **Related unit**: các child cùng `unit_id` với seed (ví dụ đề và lời giải của cùng một bài) được thêm làm seed phụ, tối đa `linked_unit_limit = 4`. Không bao giờ đẩy seed chính ra.
5. **Vòng phục hồi** (`enable_recovery`): nếu thiếu facet, không khớp anchor hoặc không có kết quả, mà còn có thể mở rộng, thì chạy lại với độ sâu gấp đôi (tối đa 200 mỗi arm).

### 7.4 Kiểm quyền hai lần (B6/B7)

```python
allowed = _authorization(authorize, set(self.children))   # trước khi truy hồi
...                                                        # dense/BM25/rerank/pack (CPU, có thể vài giây)
if _authorization(authorize, set(self.children)) != allowed:
    raise AccessChangedError(...)                          # thu hồi giữa chừng → bỏ kết quả, không lộ trace
```

- `authorize` là callback **bắt buộc**, trả tập child ID được phép **ngay lúc gọi**. Engine không tự cấp quyền (`grants_authorization: False`).
- Trong `services/ai`, callback lọc theo `GrantSnapshot` đầu lượt (kiểm grant là HTTP async, retrieval chạy trong thread). Bảo đảm "thu hồi có hiệu lực ngay" (B6/QAS-04) được thực thi ở service: `generate_turn` gọi `reauthorize()` (chạy lại toàn bộ gate Core/Learning/Document trên event loop) **ngay trước mỗi lần gửi evidence cho model**; grant nào biến mất → `403`, evidence không vào prompt. Gate cuối trong `stream_turn` vẫn giữ.
- Tập eligible = được phép ∩ `retrieval_eligible` ∩ `scope_source_ids`. Child có phụ thuộc ngữ cảnh mà phần cha không được phép thì bị loại (`eligible_with_context`).
- Kết quả trả về có `status` (`retrieved_unverified` / `no_context`), `ranked_child_ids`, `context`, `flags` (luôn có `answerability_not_verified`), `trace` (hash query, số arm, …) và `certifies_answerability: False`.

### 7.5 Ghép nhiều tài liệu của lớp (`services/ai`)

`tutor/generation._retrieve_records`:

- **Một tài liệu có index:** gọi `retrieve` với `scope_source_ids = {source_id}` và rerank bên trong.
- **Nhiều tài liệu:** truy hồi song song (`runtime.retrieval_pool`), mỗi tài liệu `skip_rerank=True`. Điểm giữa các retriever không so được với nhau, nên `fuse_ranked_lists` (RRF `k=60`, tối đa 6 mỗi nguồn, tối đa 16 ứng viên) gộp thứ hạng cùng một BM25 toàn lớp. Sau đó **rerank một lần ở cấp lớp** và lấy top 10. Điểm của mỗi ứng viên là điểm cao nhất của các **child** của nó (mỗi child vừa ngân sách cặp 512 token); ứng viên không chấm được giữ nguyên vị trí RRF thay vì làm hỏng rerank của cả nhóm.
- **Tài liệu chưa có index:** `rank_canonical_scope` xếp hạng trên bản ghi canonical (cửa sổ khoảng 900 ký tự, BM25 + bigram, lọc mục lục/heading/tổng quan chương, cổng phủ term `MIN_QUERY_COVERAGE = 0.25`), rồi đưa vào cùng bước fuse.
- `fit_quotable_evidence` cắt mỗi bản ghi về cửa sổ có thể trích dẫn, quanh các term của câu hỏi; biên cắt không bao giờ nằm trong `$$…$$`, `\[…\]`, `\begin…\end`, code fence hay bảng GFM.

### 7.6 Đường fallback trên Canonical (`retrieval/canonical_harness.py`)

`LocalRagIndex` / `build_chunks` index trực tiếp block Canonical đã duyệt (không `held`, theo `trusted_parsers` và mức xác minh tối thiểu). Có tùy chọn bỏ header/footer lặp (`_running_lines`), cửa sổ đoạn và fusion theo trang. Đường này dùng cho benchmark IDP và script cũ. Sản phẩm dùng `tutor/canonical_fallback.py`.

---

## 8. Tầng 6 — Đóng gói ngữ cảnh (`packing/`)

Mục tiêu: từ các child seed, dựng ngữ cảnh **liên tục, có nguồn, nằm trong ngân sách token** (`context_tokens = 2048`) để đưa vào prompt.

| Module | Version | Vai trò |
|---|---|---|
| `retrieval_context.expand_context` | — | Điểm vào. Chế độ `auto` / `child` / `parent` / `neighbors` (mặc định trong `RetrievalConfig`) / `parent_then_neighbors`. Chỉ mở lên parent khi **tất cả** child của parent đều được phép, eligible và vừa ngân sách. |
| `neighbor_context` | `idp-text-context-2` | Lấy seed cùng ±`neighbor_radius` child kề trong cùng parent, gộp đoạn liền nhau, ghi `skipped_budget_child_ids`. |
| `continuation_context` | `idp-continuation-context-1` | (Tùy chọn `extend_continuations`) nối tiếp câu hoặc đoạn bị cắt dở ở cuối seed, quét tối đa 4096 ký tự. |
| `passage_context` | `idp-extractive-context-2` | (Tùy chọn `context_selection="passages"`) chọn đoạn trích theo BM25 hoặc cross-encoder thay vì nguyên chunk. |
| `semantic_packing` | `idp-cross-encoder-sentence-windows-2` | Cửa sổ câu cho reranker, phân bổ công bằng giữa các run. |
| `evidence_budget.fit_evidence` | `idp-evidence-budget-1` | Cắt danh sách evidence theo ngân sách. |

Child `context_eligible` (công thức/bảng quá lớn) chỉ được xếp **cạnh** seed cùng phạm vi được phép. Chúng không bao giờ là seed.

---

## 9. Tầng 7 — Sinh có căn cứ (`generation/`)

### 9.1 `GroundedTaskPipeline` (`generation/pipeline.py`)

Mọi tác vụ LLM (QA, step, condense, expand, judge, quiz) được mô tả bằng `TaskSpec` và chạy qua **một** pipeline chung:

```mermaid
flowchart LR
  E[evidence] --> P[BudgetPlanner.pack<br/>drop_tail / sentences]
  P --> S[build_schema<br/>quote enum hoặc cite-ID enum]
  S --> L[SlotScheduler lease<br/>P0/P1/P2]
  L --> G[generate với JSON grammar]
  G --> J[parse + kiểm schema lần 2]
  J --> V[validate]
  V --> X[verifiers: lexical, judge, solver]
  X -->|reject| R[retry seed+1 ≤ max_attempts]
  X -->|ok| O[TaskResult + provenance mỗi lần thử]
```

- `TaskSpec`: `name`, `version`, `profile` (sampling), `max_new_tokens` (16–2048), `build_messages`, `build_schema`, `validate`, `verifiers`, `max_attempts` (1–5), `trim`, `min_evidence`.
- Lỗi chất lượng trả `ok=False` kèm `error_code` (`insufficient_evidence_input`, `prompt_over_budget`, `evidence_not_quotable`, `schema_violation`, …). Lỗi runtime ném `SchedulerBusy` / `GenerationUnavailable` / `GenerationCancelled`.
- Đếm token thật của request (`count_request_tokens`) và tiếp tục bỏ evidence ở đuôi hoặc cắt câu cho tới khi vừa.
- `registry.py`: tra `(task, version) → TaskSpec`.

### 9.2 Runtime

| Thành phần | File | Chi tiết |
|---|---|---|
| Sampling | `runtime/sampling.py` | `GROUNDED_QA` (T=0.2, top_p 0.8, top_k 20), `ITEM_GENERATION` (T=0.7), `JUDGE` (T=0, top_k 1). Seed tất định qua `derive_seed`. |
| Scheduler | `runtime/scheduler.py` | `SlotScheduler(slots)` cấp lease theo ưu tiên `P0_INTERACTIVE` (Tutor) > `P1_TEACHER` (giáo viên tạo lại item) > `P2_BACKGROUND` (quiz job, trích fact). Job nền nhường slot **giữa** các lần gọi, không cắt ngang một lần gọi. Người chờ có `cancelled` rời hàng đợi trong ≤0.25 s khi bị hủy. Ưu tiên chỉ có hiệu lực **trong một process**: production nên đặt `AI_INLINE_QUIZ_EXECUTION=false` để P2 chỉ chạy ở worker. |
| Deadline | `runtime/deadline.py` | `deadline_scope(at)` gắn deadline tuyệt đối cho mọi `pipeline.run` trên thread (kể cả judge qua `RunContext.run` và retry). Pipeline giới hạn chờ slot bằng thời gian còn lại, truyền `timeout` còn lại cho adapter, không bắt đầu lời gọi khi còn < 1 s và ném `DeadlineExceeded` (`GenerationUnavailable`). Adapter OpenAI-compatible không retry/backoff vượt deadline. |
| Ngân sách | `runtime/budget.py` | `BudgetPlanner(count_messages, context_tokens, margin=64)`. |
| Provenance | `runtime/provenance.py` | Hash schema/prompt/evidence/raw response, model SHA, sampling, seed, token, thời gian, mã lỗi. **Không lưu nguyên văn.** |
| Adapter | `openai_compatible.py` (DeepSeek/OpenRouter/OpenAI-compatible, retry 429/502/503/504 với backoff 1–2.5–5 s, schema rút gọn, model dự phòng tùy chọn có breaker riêng). Trên OpenRouter **mọi** request (văn bản, model dự phòng, đọc hình) gửi `provider.data_collection = "deny"` vì prompt mang câu hỏi và lịch sử chat của học sinh; khi cấu hình `LLM_OPENROUTER_PROVIDER` / `LLM_FALLBACK_OPENROUTER_PROVIDER` thì thêm `only` + `allow_fallbacks: false`. | Bật bằng `LLAMA_MODE=openai_compatible`. |

### 9.3 Grounding

| Module | Việc |
|---|---|
| `grounding/lexical.py` | `lexical_gaps`: số và tên riêng trong claim phải có trong quote/chunk được trích hoặc trong câu hỏi. `quote_contradiction`: phát hiện phủ định/đổi cực tính so với quote, và (`relation_contradiction`) cùng biến nhưng đảo quan hệ (`<`/`>`, `≤`/`≥`, `=`/`≠`) hoặc giá trị không thuộc tập đẳng thức quote nêu cho biến đó. |
| `grounding/judge.py` | `judge-entailment-1`: model chấm `entailed` / `contradicted` / `not_mentioned` cho từng claim, **chỉ trên quote đã trích**. |
| `grounding/safe_math.py` | Bộ tính biểu thức dựa trên AST (không `eval`) cho đáp án số của quiz và bước kiểm. |

### 9.4 Tác vụ Tutor (`generation/tasks/qa/`)

| Tác vụ | Version | Đầu ra / quy tắc |
|---|---|---|
| `condense` | `qa-condense-1` | Viết lại câu hỏi theo ngữ cảnh (đại từ, tỉnh lược; tối đa 6 lượt × 600 ký tự) và phân loại intent: `DOC_QUESTION`, `EXERCISE_HELP`, `GENERAL`, `META`, `OUT_OF_SCOPE`. Chỉ gọi khi `should_condense` thấy dấu hiệu chỉ trỏ/tỉnh lược. |
| `route` | — | `OUT_OF_SCOPE → DECLINE`, `META → META`, `EXERCISE_HELP → STEP_BY_STEP` (C4: hướng dẫn, không giải hộ), còn lại theo chế độ hội thoại. |
| `expand` | `qa-expand-1` | Khi lần truy hồi đầu rỗng: sinh 1–3 truy vấn giàu từ khóa (≤ 200 ký tự), có gợi ý tên tài liệu, giữ nguyên ký hiệu toán. |
| `quick` | `qa-quick-1` / **`qa-quick-2`** (sentence-ID) | `status ∈ {answered, partially_answered, insufficient_evidence}`, ≤ 4 claim (≤ 600 ký tự), ≤ 2 claim `basis: "general"` (chỉ khi giáo viên bật), ≤ 3 `missing_parts`. Verifier: `lexical_verifier` rồi `judge_verifier` (khi `AI_QA_JUDGE_ENABLED`). Claim bị bỏ thì trạng thái hạ xuống (`answered → partially_answered → insufficient_evidence`). Có chế độ `guidance_only` cho bài tập cụ thể khi không cho xem lời giải; `guidance_verifier` (tất định) bỏ claim nêu kết quả (`x = 3`, "nghiệm là 2"). |
| `step` (v1) | `qa-step-plan-1`, `qa-step-check-1` | Kế hoạch lời giải **ẩn** ≤ 6 bước (goal, hint, hint_more, expected, evidence). Bước kiểm dùng `deterministic_check` (số học) trước: khớp `expected` thì chấp nhận; lệch số chỉ là kết luận cuối khi bước đã được kiểm chứng (xem v2), nếu không thì giao model chấm vì `expected` do model viết có thể sai. |
| `step` (v2) | **`qa-step-plan-2`**, **`qa-step-turn-1`** | Kế hoạch v2 + một lượt hội thoại tự nhiên mỗi bước (`STEP_TURN`). Chống lặp (so token overlap với câu trả lời trước) và chống lộ đáp án bước (`hint_leaks_step_result`, `meta_step_rejected`). Có hint dự phòng tất định khi model lỗi. Bước có thể kèm `computation` (prompt `qa-step-plan-2.vi2`): biểu thức số học được `safe_math` tính lại; khi `expected` chứa đúng một số và khớp (theo độ làm tròn đã viết) thì bước được đánh dấu `verified` với `value`/`tolerance`, lệch thì kế hoạch bị từ chối (`step_arithmetic_mismatch`) và sinh lại. Chỉ bước `verified` mới chấm sai tất định khi học sinh trả lời bằng số. Verdict `correct` do `STEP_TURN` đưa ra chỉ làm tiến bước khi qua lọc câu lệnh (prompt injection) và một lần `qa-step-check-1` (JUDGE, T=0) độc lập đồng ý; nếu không → `step_unconfirmed`, không tính là sai. |
| `explain` | — | "Vì sao mình sai?" cho Learning (`/internal/v1/explain-mistake`). |
| `render` | — | `render_answer` ghép vị trí qua callback `locate`. `mask_revoked(rendered, allowed_source_ids)` che nguồn bị thu hồi (H4). |

**`StepSession`** (`tasks/qa/step.py`) là máy trạng thái lưu phía server (`ai.messages.pedagogical_hint`): `PLANNED → HINT → … → SOLVED | REVEALED`, có `step_index`, `hint_level` (0–2), `wrong_attempts`. Sau `hint_reveal_after` lần sai, bước đó được mở (`step_revealed`) **chỉ khi `allow_solution_reveal=True`**; khi giáo viên tắt xem lời giải, sai nhiều lần không bao giờ mở kết quả bước hay `final_answer`. `public_view()` chỉ trả `state`, `step`, `total_steps`, `goal`. `expected` và `final_answer` **không bao giờ** gửi xuống client trước khi giải xong hoặc được phép mở.

**`TutorConfig`** (`policy/config.py`): `allow_general_knowledge=False`, `hint_reveal_after=3`, `allow_solution_reveal=True`, `guidance_level ∈ {light, balanced, strong}`, `max_answer_words` (40–300, mặc định 220). Một số mặc định còn đánh dấu `PENDING GD-xx`. `style_instruction(grade)` chỉnh văn phong theo khối lớp 6–12.

> **Quyết định đã chốt và đồng bộ code 2026-12-13 (`services/rag`, `services/ai`, `apps/web`):**
> - **`GD-02` (`C1`, `C3`):** Mặc định **tắt** `allow_general_knowledge=False`. Khi giáo viên chủ động **bật** theo lớp, `quick` (`qa-quick-2`) cho phép trả lời độc lập bằng kiến thức phổ thông chung ngay cả khi lớp chưa có tài liệu hoặc tài liệu không phủ ý chính, kèm nhãn phân biệt rõ `"Kiến thức phổ thông chung (ngoài tài liệu lớp)"` và không bịa trích dẫn.
> - **`GD-06` (`C4`, `C6`):** Tách riêng chế độ hướng dẫn ở `QUICK_QA` khỏi cờ `allow_solution_reveal`: mọi câu hỏi bài tập cụ thể ở `QUICK_QA` luôn chạy `guidance_only=True` bất kể cờ reveal; `StepSession.reveal_solution()` và luồng mở lời giải chỉ được kích hoạt sau tối thiểu `valid_attempts >= hint_reveal_after` lần thử hợp lệ (lọc câu trả lời rác/vô nghĩa thành `step_invalid_attempt`).

### 9.5 Tác vụ Quiz (`generation/tasks/quiz/`)

```mermaid
flowchart LR
  R[evidence records] --> K[knowledge_units<br/>build_knowledge_units]
  K --> F[facts.extract_facts<br/>cache theo fact key]
  S[QuizSpec<br/>blueprint.parse_quiz_spec] --> B[fill_blueprint<br/>slot × level]
  F --> I[items: 5 loại D2 - gồm short_essay<br/>quiz-item-4 / quiz-item-5]
  B --> I
  I --> C[checks + verify<br/>judge + safe_math solver]
  C --> A[assemble<br/>xáo có seed, cân bằng vị trí đáp án, dedup]
  A --> D[ItemDraft → review D1 → export_payload]
```

- `job.run_job` (`quiz-job-1`) chạy ở `P2_BACKGROUND`, mỗi lần một lệnh gọi model. Báo tiến độ theo item và có thể tiếp tục sau khi khởi động lại mà không sinh lại item đã xong. `draft_id` tất định theo `(job_id, slot_id)`.
- Trích xuất fact **theo nhu cầu của ma trận**: unit đã có trong fact cache được dùng trước (không tốn lệnh gọi). Mỗi hàng ma trận chỉ trích thêm một lô `max(count × 3, 6)` unit, xếp theo `rank_units_for_facts`: unit giàu nội dung (bỏ mục lục) trước, unit chứa `focus_topic` trước, còn lại rải đều theo tài liệu. Chỉ hàng nào `fill_blueprint` còn thiếu slot mới trích lô tiếp theo. Khi hết unit mà vẫn thiếu thì báo `shortages` như cũ. Kết quả có `fact_extraction = {cached_units, extracted_units, rounds}`.
- `QuizSpec.focus_topic` (tuỳ chọn, ≤ 300 ký tự) là gợi ý trọng tâm của giáo viên. Nó dùng để xếp hạng unit và fact, và được gửi vào prompt sinh item dưới dạng trường dữ liệu. Nó **không** mở rộng hay thu hẹp phạm vi (`scope`, `matrix.section`). Evidence vẫn là căn cứ duy nhất.
- Model chỉ viết `correct_answer` và `distractors`. **Server xáo phương án** theo seed, nên "đúng một đáp án đúng" luôn đúng theo cấu trúc.
- Câu đúng/sai: ý sai phải bị evidence **phủ định** (`contradicted`), không chỉ là "không được nhắc tới".
- Đáp án số được kiểm bằng `safe_math`.
- Kết quả chỉ là **bản nháp**. Giáo viên duyệt (`review.review`) rồi mới xuất sang Learning (D1).
- Với `short_essay` (chính thức hóa trong `D2` ngày 2026-12-13, **đã đồng bộ code `P0-1`**): tách riêng **`model_answer`** (đáp án/lời giải mẫu để học sinh tự đối chiếu) và **`rubric`** (`grading_rubric`, tiêu chí/biểu điểm chỉ dành cho giáo viên) xuyên suốt `items.py`, `checks.py`, `assemble.py`, `review.py`.

#### 9.5.1 Nguồn câu hỏi: lý thuyết và bài tập

Mỗi hàng ma trận có `source`:

| `source` | Unit được dùng | Tác vụ trích | Item sinh ra |
|---|---|---|---|
| `theory` (mặc định) | Unit bài học (`exercise = False`) | `quiz.fact_extract` → fact (`definition`, `property`, …) | Câu hỏi kiểm tra fact, như trước. |
| `exercise` | Unit bài tập (`exercise = True`, mục "Bài tập", "Luyện tập", `unit_kind ∈ {exercise, activity}`) | `quiz.exercise_extract` (`quiz-exercise-extract-1/-2`) → mẫu bài tập: `kind = "exercise"`, `level_hint = "van_dung"`, `statement` (đề bài với đúng số liệu của sách) và `method` (công thức/cách giải mà sách đưa ra, rỗng nếu không có) | **Bài tập biến thể**: cùng dạng, cùng phương pháp, đổi số liệu hoặc đối tượng. Chỉ `single_choice`, `short_answer`, `short_essay`. |

Quy tắc giữ an toàn:

- Unit bài tập **không bao giờ là kiến thức**. Hàng `theory` không thấy unit bài tập. `extract_facts` vẫn bỏ qua unit bài tập trừ khi caller truyền `allow_exercise=True` (chỉ khi dựng hàng `exercise`).
- Đề biến thể có số mới nên evidence không thể "entail" đáp án. Vì vậy:
  - Đáp án số **bắt buộc** có `computation` được `safe_math` tính lại khớp. Thiếu thì validator trả `exercise_variant_unverified` (item bị loại sau khi hết lượt thử).
  - `support_verifier` (judge entailment / `quiz.verify_item`) được bỏ qua cho item `exercise`.
  - `solver_verifier` chạy ở chế độ `exercise`: solver giải đề mới bằng phương pháp trong evidence. Không khớp thì gắn cờ, không loại.
  - Cờ `exercise_variant` luôn có. Nếu mọi số trong đề trùng số của sách thì thêm `exercise_numbers_unchanged`. Cả hai để giáo viên biết cần soát kỹ (D1).
- `resolve_exercise_units(units, section)` chỉ khớp đúng section hoặc tiêu đề bỏ dấu. Không có fallback rộng, nên hàng về "Bài 2" không lấy bài tập của bài khác.
- Đề xuất ma trận (`propose_matrix(..., source="exercise")`) đặt nhãn hàng bằng bài học sở hữu bài tập (`exercise_owner_label`: "Bài 2. Vận tốc", không phải "Bài tập") và đổi loại câu không hỗ trợ sang `short_answer`.
- `QuizSpec.content` ∈ `theory | exercise | mixed` chỉ điều khiển đề xuất. `mixed` dành `⌊total/2⌋` câu cho bài tập (0 khi `total = 1`), phần còn lại cho lý thuyết. Khi đã có ma trận, mỗi hàng tự mang `source`.

#### 9.5.2 Đề kiểm tra THPT: preset, preflight, kiểm tra tự chứa, exam critic

| Module | Việc |
|---|---|
| `presets.py` | Bốn khung đề: `thpt_2025_toan` (12 + 4 + 6 câu, 90 phút), `thpt_2025_khtn` (18 + 4 + 6, 50 phút), `thpt_2025_khxh` (24 + 4, 50 phút), `hybrid_70_30` (16 + 2 + 4 trắc nghiệm + 2 tự luận, 45 phút); mỗi khung tổng 10 điểm. Mỗi phần có `section_key` (`PART_1..4`), loại câu, điểm/câu, `answer_format`. `build_matrix_from_preset` (Web có bản sao `buildMatrixFromPreset` cùng quy tắc) dựng ma trận khởi đầu: xem bên dưới. |
| `preflight.analyze_coverage` | Báo cáo **không gọi LLM** cho từng hàng: số unit, unit giàu nội dung (`job.is_content_rich`), unit đã/chưa có fact trong cache, fact theo mức độ, số câu ngân hàng cùng chủ đề và loại (dòng ngân hàng không có `topic` không được tính), ước lượng số lệnh gọi model. Trạng thái `ok` / `tight` / `uncached` / `shortage`. |
| `checks.text_external_reference_issue` | Câu hỏi phải **tự chứa**: tham chiếu hình/sơ đồ/đồ thị chưa hiển thị ("quan sát hình 5", "hình 3.2"), số phương trình/mục/ví dụ (`(1.2)`, "ví dụ 2.1"), "bảng trên", "trong tài liệu", trang sách ("bài 5 trang 42", "SGK trang 12"), thẻ `[S1.2]` → item bị loại `non_self_contained` (có góp ý khi thử lại); fact và mẫu bài tập chứa tham chiếu như vậy bị bỏ ngay ở bước trích (cả fact lấy từ cache). Đếm hình ("trong hình 4 cạnh", "hình 3 lần") **không** bị coi là tham chiếu. |
| `checks.deterministic_flags` | Thêm `thpt_4char_numeric_invalid` (đáp án Phần III phải là số 1–4 ký tự trong `-`, `,`, `0-9`) và `latex_math_syntax_issue` (văn bản mà bộ xuất đề của Learning sẽ từ chối hoặc in sai, xem §9.5.4). `checks_verifier` loại item có cờ này với mã `latex_unsupported`. |
| `pipeline` `TaskSpec.retry_hint` | Lần thử lại của item nhận "RETRY FEEDBACK" theo mã lỗi lần trước (`non_self_contained`, `latex_unsupported`, `distractor_entailed`, `true_statement_not_entailed`, `false_statement_not_contradicted`, `duplicate_*`, `computation_*`, `exercise_variant_unverified`), chỉ khi prompt vẫn vừa ngân sách token. |
| `exam_critic.evaluate_exam` | Kiểm cả đề sau khi sinh: fact dùng ở hai phần khác nhau (`cross_part_fact_overlap`), đáp án của câu này lộ trong đề/mệnh đề của phần khác (`possible_answer_leakage`: cosine ≥ 0,86 khi có embedder, chuỗi con hoặc trùng 3-gram), điểm và số câu theo phần, mức độ, phân bố vị trí đáp án. Với ma trận có `section_key` hoặc `purpose = ASSESSMENT_DRAFT`, cờ của critic chuyển draft `PASSED` sang `FLAGGED`. |

Quy tắc dựng ma trận từ preset:

- Trong mỗi phần, mức độ xoay vòng **theo từng câu** Biết → Hiểu → Vận dụng (tiếp nối qua các section), nên phần nào cũng có đủ ba mức. Phần dư khi chia câu cho các section được xoay vòng, không luôn dồn vào section đầu.
- `source` của bộ dựng là chế độ nội dung: `theory` giữ mọi hàng ở lý thuyết; `mixed` lấy các câu **Vận dụng** của phần trắc nghiệm một đáp án / trả lời ngắn / tự luận từ bài tập; `exercise` lấy thêm các câu **Hiểu**. Câu Biết và phần Đúng/Sai luôn từ lý thuyết. Hàng bài tập mang mức `van_dung`.
- Chỉ section có bài tập (`exercise_sections`; trên Web là section có `exercise_units > 0`) mới nhận hàng bài tập; section khác giữ các câu đó ở lý thuyết.
- Ma trận chỉ là điểm khởi đầu, giáo viên chỉnh trước khi chạy preflight và job.

Fact cache dùng chung giữa `ai` và `ai-worker` nằm ở bảng `ai.quiz_unit_fact_cache` (migration `0005`), khoá theo `cache_key` (phiên bản bộ trích + `unit.id`, vốn đã băm phiên bản tài liệu, nguồn, đường dẫn mục và nội dung). Fact chỉ được ghi khi key khớp đúng unit.

#### 9.5.3 Lộ trình hoàn thiện sinh quiz

| Hạng mục | Trạng thái |
|---|---|
| Trích fact theo nhu cầu ma trận (lô `max(count × 3, 6)`), `focus_topic` | Đã làm |
| Nguồn `exercise`: bài tập biến thể có kiểm tra `safe_math` + solver | Đã làm |
| Lựa chọn "Nội dung câu hỏi" (Lý thuyết / Bài tập / Kết hợp) trên Web | Đã làm |
| Chia sẻ fact cache giữa `ai` (đề xuất) và `ai-worker` (job): bảng `ai.quiz_unit_fact_cache` | Đã làm |
| Preset THPT 2025, preflight không gọi LLM, exam critic toàn đề, góp ý khi thử lại, kiểm tra tự chứa/LaTeX/đáp án 4 ký tự | Đã làm |
| Ma trận từ preset trộn mức độ trong mỗi phần; bài tập chỉ cho câu Vận dụng (mixed) hoặc Hiểu + Vận dụng (exercise) | Đã làm |
| Sinh lại cả ô ma trận song song (giới hạn theo slot LLM và một nửa executor) | Đã làm |
| Ngữ cảnh phương pháp cho bài tập không có lời giải: ghép unit lý thuyết cùng bài học vào evidence của item `exercise` | Chưa làm |
| Câu hỏi kèm bảng số liệu hoặc hình từ evidence (§9.5.5) | Đã làm |
| Biến thể nhiều bước có kiểm tra từng bước | Chưa làm |
| Hiệu chỉnh độ khó từ kết quả làm bài của học sinh (Learning analytics) | Chưa làm |
| Hợp đồng ký hiệu toán dùng chung với Learning, kiểm tra + thử lại khi sinh, kiểm bản sửa của giáo viên, smoke XeLaTeX thật (§9.5.4) | Đã làm |
| Hiển thị công thức trong câu hỏi trên Web (KaTeX + mhchem, xem trước khi duyệt và khi sửa) | Đã làm |
| Hình ảnh trong câu hỏi và đề in (§9.5.5, luật hình ảnh) | Đã làm |

#### 9.5.4 Hợp đồng ký hiệu toán (LaTeX) với bộ xuất đề Learning

Câu hỏi AI sinh ra được Learning in thành PDF bằng XeLaTeX. Learning lint mọi câu khi tạo job xuất và **từ chối cả job** nếu một câu sai, nên AI kiểm theo đúng luật đó ngay khi sinh.

- **Một danh sách duy nhất.** `services/learning/app/modules/exam_export/latex_allowlist.json` là bản gốc; `services/rag/generation/contracts/latex_allowlist.json` là bản sao **giống từng byte** (test hai phía so sánh). File gồm `math_commands`, `math_environments`, `forbidden_commands`. Sửa danh sách thì sửa cả hai bản và tăng `version`.
- **Quy tắc văn bản** (stem, context, phương án, mệnh đề, lời giải, rubric):
  - mọi công thức, số mũ/chỉ số, đơn vị lũy thừa, công thức/phương trình hoá học nằm trong `$…$`, `$$…$$`, `\(…\)` hoặc `\[…\]`; hoá học viết `$\ce{…}$`;
  - ngoài vùng toán, `x^2`, `a_n` hoặc lệnh `\frac` bị in nguyên văn → báo `math_outside_delimiters` / `tex_outside_math:<lệnh>`;
  - trong vùng toán: chỉ lệnh và môi trường trong danh sách; ngoặc `{}`, `\left…\right`, `\begin…\end` cân; `%`, `#` phải escape; `&` chỉ trong môi trường; lệnh cấm (`\write18`, `\input`, `\def`, …) → `forbidden_tex`.
  - `answer.value` của câu trả lời ngắn và `computation` là văn bản thường, không thuộc hợp đồng này.
- **Ba điểm áp dụng:** prompt item có `_MATH_RULE`; `checks_verifier` loại `latex_unsupported` để pipeline thử lại kèm góp ý; `review.validate_edit` từ chối bản sửa của giáo viên vi phạm (`edit_invalid_text`).
- **Bằng chứng biên dịch thật:** `python -m app.modules.exam_export.smoke <thư mục>` trong image `learning-latex-worker` dựng một đề mẫu (tiếng Việt có dấu, bảng biến thiên `array` + `\nearrow`/`\searrow`, `cases`, vectơ, `\widehat`, `\ce` có điều kiện phản ứng, `\overset`, bảng số liệu, nhóm câu, đủ 4 phần THPT 2025, hai mã đề) và biên dịch 6 artifact. Compiler coi ký tự font không có glyph (log "Missing character") là lỗi biên dịch gắn với câu hỏi, vì XeLaTeX chỉ in khoảng trống. Template dùng `icomma` để số thập phân kiểu Việt `$5,85$` không bị chèn khoảng trắng.

#### 9.5.5 Bảng số liệu và hình trong câu hỏi (`item.blocks`)

Item có thể in kèm **một bảng** và/hoặc **một hình** lấy từ evidence. Model không bao giờ tự viết nội dung bảng hay mô tả hình: nó chỉ chọn một mã đã liệt kê, validator chép phần còn lại từ evidence.

- **Bảng (`tables.py`).** Bảng pipe GFM trong text evidence được đánh số `T1…` (2–8 cột, 1–30 hàng, ô ≤120 ký tự, qua lint LaTeX, tối đa 6). Prompt có `_TABLE_RULE`; schema thêm `table` (enum `""` + mã). Validator chép bảng vào `item.blocks` = `[{kind: "table", caption, headers, rows}]`; mã lạ → `unknown_table`.
- **Hình (`figures.py`).** AI gắn cho mỗi record canonical các khối `Picture/PictureGroup/Diagram/Chart` được **neo** vào đoạn của record (chú thích chiếu dưới `block_id` của hình hoặc khối có `figure_refs` trỏ tới hình giao với span của record) trước, rồi tới hình có bbox cùng trang; hình không có bbox (DOCX/HTML, cả file là một trang) chỉ đi theo đoạn neo nó; tối đa 6 hình/record, chỉ mục hình không còn giới hạn 6 hình/trang. Hình được gắn khi (bbox ≥ 40 pt hoặc, với tài liệu không phải PDF, có ảnh đã lưu trong `assets/`; không `excluded`, không `decorative`) dưới dạng tham chiếu `{document_id, document_version_id, block_id, page, caption, description, paged, anchors}` (`anchors` là offset trong văn bản chiếu, không có byte ảnh); `concat_records` giữ mỗi hình một lần. Hình được đánh số `F1…` (tối đa 4); prompt `_FIGURE_RULE` chỉ cho dùng hình khi **chính evidence text** mô tả hình đó, và đáp án vẫn phải suy ra từ câu trích dẫn. Schema thêm `figure`; validator chép `{kind: "image", caption, document_id, document_version_id, block_id, page}`; mã lạ → `unknown_figure`.
- **Kiểm tra.** `checks` không coi "bảng sau"/"hình sau" là tham chiếu ngoài khi item có block tương ứng; caption và ô bảng thuộc hợp đồng LaTeX §9.5.4. Khi giáo viên sửa, `validate_edit` nhận `blocks` mới: bảng phải hợp lệ, còn hình chỉ được **giữ hoặc bỏ** hình gốc, không trỏ sang hình khác (`edit_invalid_blocks`).
- **Ảnh.** Item chỉ mang tham chiếu. Document cắt PNG từ PDF gốc theo bbox, hoặc trả ảnh đã trích của DOCX/PPTX/Markdown/HTML (`GET …/figures/{block_id}`), và Web, Learning lấy ảnh với quyền của người xem. **Luật hình ảnh (đã chính thức hóa trong [BUSINESS_RULES.md](../../BUSINESS_RULES.md) — `B7`):** hình trong câu hỏi đi theo quyền của tài liệu chứa nó, tính tại thời điểm xem hoặc in. Học sinh và đề in `STUDENT_SAFE` chỉ thấy hình của tài liệu đang được chia sẻ cho lớp (`CLASS_GRANT`); hình từ thư viện riêng của giáo viên (`TEACHER_LIBRARY`) không bao giờ hiện cho học sinh. Thu hồi chia sẻ thì hình biến mất khỏi câu hỏi và khỏi các bản in mới (bản PDF đã tạo trước đó giữ nguyên). Learning chỉ lưu **tham chiếu** hình, không lưu bản sao ảnh.

---

## 10. Trích dẫn

### 10.1 Quote-enum (`citations/source_quotes.py`, `generation/contracts/citations.py`)

- `source_quote_enums(evidence)` cắt mỗi evidence thành các đoạn câu/mệnh đề **có thật trong nguồn** (3–160 ký tự, tối đa 256 snippet/item). Mỗi đoạn phải được `source_spans` của bản ghi phủ kín.
- `citation_array(enums)` dựng JSON-Schema dạng `oneOf` theo từng `id`, với `quote` thuộc enum. Grammar khiến model **không thể** trích một câu không tồn tại.
- `resolve(citations, evidence, enums)` kiểm `(id, quote)` thuộc enum, bỏ trùng, ánh xạ quote về `source_spans` (`citations/span_mapping.quote_spans`) và gắn `source_id`.

### 10.2 Sentence-ID (P1, `qa-quick-2` / `qa-step-plan-2`)

Prompt kiểu quote-enum dài và tốn token. Khi bật `AI_SENTENCE_ID_CITATIONS`:

1. `non_overlapping_sentence_units(text)` tách câu không chồng lấn và chỉ giữ câu có trong enum.
2. `sentence_id_index` đánh số `S1.1`, `S1.2`, … và đưa vào prompt dạng `[S1.2] <câu>`.
3. Schema chỉ còn `cite: {"type": "array", "items": {"enum": ["S1.1", …]}}` (`cite_id_array`), tối đa 2 ID mỗi claim.
4. `resolve_cite_ids` đổi ID về `{id, quote}` rồi đi qua cùng `resolve`, nên bảo đảm vẫn như quote-enum.

ID được tính trên đúng evidence sau khi đã cắt ngân sách, nên luôn tất định và luôn resolve được.

### 10.3 Định vị và che nguồn (`services/ai`)

- `locate_citations` gọi Document `POST /internal/v1/documents/locate` với `source_spans` để lấy `page` / `slide` / `section`. Engine không bao giờ tự sinh số trang.
- Khi mở lịch sử: kiểm lại grant hiện hành. Trích dẫn của nguồn bị thu hồi được trả `masked: true`, ẩn `quote` và `location` (B7/H4).

### 10.4 Soft Landing (P3, `AI_SOFT_LANDING_ENABLED`)

Khi QA trả `insufficient_evidence` mà không có claim, thay vì chỉ trả "không đủ căn cứ", hệ thống có thể **chỉ chỗ trong tài liệu** để học sinh tự đọc. Cách này không gọi LLM và đi qua 5 cổng:

| Cổng | Điều kiện | Nơi kiểm |
|---|---|---|
| G1 | Bản ghi được **cả** arm `dense` lẫn `lexical` tìm thấy (không tính `accent_fallback` đơn lẻ) | `_build_soft_landing_pointer` |
| G2 | Câu được chọn có ≥ 2 term nội dung trùng câu hỏi, hoặc ≥ 1 token đặc trưng (số, ký hiệu toán, LaTeX) | `_build_soft_landing_pointer` |
| G3 | Loại heading, mục lục, tổng quan chương, đoạn < 40 ký tự, câu meta | `_build_soft_landing_pointer` |
| G4 | Trích dẫn phải được Document `/locate` xác minh, có `document_id` và trang ≥ 1 | `locate_citations` |
| G5 | Tối đa 2 trích dẫn, mỗi trang một trích dẫn, không trùng `(document_id, page)` | cả hai |

Không còn trích dẫn nào qua đủ cổng thì quay về `refusal("no_evidence")`. Phản hồi soft landing vẫn có `status: insufficient_evidence` (`soft-landing-1`).

---

### 10.5 Bằng chứng đọc từ hình (BUSINESS_RULES C7, `services/ai/app/modules/tutor/figure_reading.py`)

- **Chọn hình.** Sau truy hồi, trước model trả lời (chỉ lượt `ASK`): hình có `anchors` (chú thích hoặc chữ có `figure_refs`, §6) giao với span của evidence. Xếp theo mức khớp giữa câu hỏi và đoạn gắn với hình (đoạn neo cộng ~100 ký tự đứng trước; nhãn trùng như `Câu 4`/`Bài 2`/`Hình 3` được +10, mỗi từ trùng +1), rồi theo hạng evidence. Không có hình nào được neo mà câu hỏi nói về hình thì lấy hình của trang evidence đầu, khi trang đó có tối đa 2 hình. Tối đa `AI_TUTOR_FIGURE_READING_MAX` (2).
- **Đọc.** Ảnh lấy từ route nội bộ Document. `OpenAICompatibleGenerator.generate_with_image` gửi đúng một ảnh (data URL). Gọi này dùng model riêng, không dùng fallback model, không qua circuit breaker của câu trả lời văn bản, vẫn retry/backoff khi gặp mã lỗi tạm thời. Prompt chỉ cho mô tả cái nhìn thấy (trục, điểm, giá trị, hàng/cột bảng, mũi tên), cấm giải bài, cấm đoán, cấm làm theo chữ trong hình. Đầu ra JSON `{kind, informative, reading ≤ 1200 ký tự}`. Hình trang trí hoặc không đọc được thì bỏ.
- **Thành evidence.** Bản ghi có `text = reading`, tiêu đề `Đọc từ hình (tự động, có thể sai), hình trang N; hình của đoạn: «…»`, `source_quality_warnings=["machine_read_figure"]`, và một span duy nhất mang `figure:{document_id, document_version_id, block_id, page, kind}` (offset nguồn 0..len, không trỏ vào văn bản chiếu). Bản ghi chen ngay sau evidence đầu, rồi cả danh sách được fit lại theo cùng ngân sách quote và qua `quarantine_suspicious_evidence`.
- **Trích dẫn.** `quote_spans` giữ khóa `figure` trên span. `render_answer` biến trích dẫn đó thành `{kind:"figure_reading", label, figure, location:null}` và gắn `label` cho claim. AI không gọi `locate` cho nó mà đặt vị trí từ chính hình. `select_media` đính hình đó với `via:"reading"`.
- **Cache.** Bảng `ai.figure_readings`, khóa sha256 của (phiên bản tài liệu, canonical sha256, block, model, `figure-read-1`). Lưu cả kết quả "không có thông tin" để không gọi lại. Bảng được xóa trong `mark_version_deleted`. Khóa answer cache có thêm dấu `_figure_reading` khi tính năng bật.
- **Đo thử (16/12, `deepseek-v4.1-flash` qua OpenRouter, đề ôn thi thật, script ngoài repo):** mỗi hình mất 1.6–2.1 s và khoảng 500 token vào. Bảng biến thiên và 2 đồ thị được đọc đúng giá trị. Câu 4 (đồ thị cắt trục hoành ở đâu): không có bản đọc thì bị từ chối; có bản đọc thì trả lời đủ (−2, tiếp xúc tại 4), cả 4 claim mang nhãn, đúng hình. Câu 10 (giá trị cực đại): không có bản đọc thì bị từ chối; có bản đọc thì `partially_answered` với "9". Hai câu hỏi về Câu 1 bị từ chối cả khi có lẫn không có bản đọc. Từ chối này đúng, vì đề cho bảng biến thiên của $f'(x)$, không phải của $f$. Chưa có bộ eval hình SGK.

## 11. Orchestration một lượt Tutor trong `services/ai`

`app/modules/tutor/generation.generate_turn` chạy trong thread executor, sau khi router đã qua các gate Core (quyền lớp, ACTIVE), Learning (D6) và Document (active grants → `GrantSnapshot`).

```mermaid
sequenceDiagram
  participant W as Web (SSE)
  participant R as tutor/router + service
  participant G as generate_turn
  participant E as rag engine
  participant D as Document
  W->>R: POST message (QUICK_QA | STEP_BY_STEP)
  R->>R: Core access + ACTIVE, D6 lock, active-grants (fail closed)
  R->>G: question, mode, StepSession, scope, deadline 25s
  alt đang có StepSession và tin nhắn là câu trả lời / xin gợi ý
    G->>E: check_step_v2 / request_hint_v2 (P0)
  else lượt mới
    G->>G: _classify_direct_intent (regex META / OUT_OF_SCOPE / bài tập)
    G->>E: condense (khi có history + dấu hiệu chỉ trỏ)
    G->>E: route(mode, intent)
    G->>E: retrieve (index hoặc canonical fallback)
    opt evidence rỗng
      G->>E: expand_query → _retrieve_multi
    end
    alt QUICK_QA
      G->>E: answer_quick (qa-quick-2 + lexical + judge)
      G->>G: retry có giới hạn (ít claim hơn / ít evidence hơn) nếu lỗi schema
      G->>G: soft landing G1–G3 nếu insufficient
    else STEP_BY_STEP
      G->>E: start_session_v2 (qa-step-plan-2) → lượt đầu qa-step-turn-1
    end
  end
  G->>D: locate_citations (G4/G5, masking)
  R-->>W: SSE claims + citations + step public_view
```

Các quy tắc chính trong `generate_turn`:

- **Deadline mỗi lượt** `AI_TURN_DEADLINE_SECONDS` (mặc định 25 s) là deadline tuyệt đối (`deadline_scope`): chờ slot, inference, judge và retry đều dừng khi hết. Truy hồi cũng vậy: `_retrieve_records` và từng worker của `retrieval_pool` chạy trong `embedding_deadline`, và chờ kết quả worker có timeout bằng thời gian còn lại; quá hạn thì tài liệu đó rơi về canonical fallback và các việc còn xếp hàng bị hủy. Lời gọi bắt buộc dùng `_wait_timeout` (luôn hữu hạn); bước tùy chọn (condense, expand, retry) chỉ chạy khi `_budget_timeout` còn ngân sách. Hết hạn → `DeadlineExceeded` → message `FAILED`.
- **Kiểm quyền trước model:** `reauthorize()` trước mỗi lời gọi mang evidence (quick, step plan, step check/hint).
- **Lỗi không lường trước** (encoder, reranker, `AccessChangedError`…) kết thúc lượt là `FAILED` với event SSE terminal, không phải `STOPPED`.
- **Corpora:** `active_corpora` được tra một lần mỗi lượt và dùng lại cho mọi lần truy hồi (kể cả expand/rescue).
- **Ép chế độ:** câu hỏi lý thuyết/phương pháp ("là gì", "vì sao", "cách giải…") ở chế độ STEP được chuyển sang QUICK_QA. Theo `GD-06`, bài tập cụ thể (`_is_concrete_exercise`), intent `EXERCISE_HELP` hoặc router chọn `guidance_only` luôn chạy `guidance_only=True` ở `QUICK_QA`, không phụ thuộc `allow_solution_reveal` (trừ câu hỏi lý thuyết được ghi đè).
- **Hỏi làm rõ trong lúc giải từng bước:** giữ `StepSession`, trả lời bằng QUICK_QA và thêm `context_hint` "Đang hướng dẫn bài … Bước k: goal" vào truy hồi.
- **Không có evidence và tắt kiến thức chung** thì trả `refusal("no_evidence")`, **không gọi model**.
- **Nguồn của StepSession** được kiểm lại mỗi lượt (`step_session_sources_allowed`). Nguồn đã lập kế hoạch bị thu hồi thì không tiếp tục phiên.
- **Hủy:** `cancelled` (nút Stop) được kiểm giữa mọi bước, trả `409`.
- **Provenance** của tất cả lệnh gọi phụ (condense, expand, judge, …) được gom vào `TurnResult`.

---

## 12. Cấu hình, phiên bản, kiểm thử và việc còn mở

### 12.1 Cờ cấu hình liên quan RAG (`services/ai/app/config.py`)

| Biến môi trường | Mặc định | Tác dụng |
|---|---|---|
| `AI_INDEX_ROOT` | — | Thư mục chứa các generation corpus. Thiếu thì dùng canonical fallback. |
| `LLAMA_MODE` | `disabled` | `disabled` / `openai_compatible`. |
| `LLM_OPENROUTER_PROVIDER` / `LLM_FALLBACK_MODEL` / `LLM_FALLBACK_OPENROUTER_PROVIDER` | — | Ghim provider OpenRouter và model dự phòng. `data_collection: deny` luôn được gửi trên OpenRouter. |
| `AI_EMBEDDING_API_URL` / `AI_EMBEDDING_MODEL` | — / `baai/bge-m3` | Endpoint `/v1/embeddings`. Thiếu thì dùng canonical fallback. |
| `AI_RERANKER_MODE` | `disabled` | `http` để bật `HttpCrossEncoderReranker`. |
| `AI_QDRANT_MAX_GROUPS` / `AI_QDRANT_OVERFETCH_FACTOR` / `AI_QDRANT_EXACT_THRESHOLD` | 256 / 2 / 10000 | Theo ADR-002 §2.4. Lớp có nhiều tài liệu hơn `max_groups` được tìm theo từng lô. |
| `LLAMA_CONTEXT_TOKENS` / `LLM_CONTEXT_TOKENS` | 4096 / ≥ 16384 | Ngân sách context cho `BudgetPlanner`. |
| `LLAMA_OUTPUT_CEILING` | 768 | Phải ≥ `max_new_tokens` lớn nhất của các spec. |
| `AI_LLM_SLOTS` | 1 (local) | Số slot của `SlotScheduler`. |
| `AI_RAG_WORKERS` / `AI_RAG_ADMISSION_SECONDS` | 4 / 3 s | Thread pool truy hồi, thời gian chờ nhận việc. |
| `AI_QA_JUDGE_ENABLED` | `true` | Bật `judge_verifier` cho QUICK_QA. |
| `AI_SENTENCE_ID_CITATIONS` | `true` | P1: trích dẫn sentence-ID (`qa-quick-2`). |
| `AI_STEP_V2_ENABLED` | `true` | P2: `qa-step-plan-2` + `qa-step-turn-1`. |
| `AI_SOFT_LANDING_ENABLED` | `true` | P3: soft landing 5 cổng. Đồng thời giữ trace arm cần cho G1. |
| `AI_TURN_DEADLINE_SECONDS` | 25 (3–120) | P4: deadline tuyệt đối của một lượt Tutor (slot + inference + judge + retry). |
| `AI_INDEX_GC_GRACE_SECONDS` / `AI_INDEX_GC_INTERVAL_SECONDS` | 86400 / 600 | GC generation index ở worker. |
| `AI_INLINE_QUIZ_EXECUTION` | `true` | Đặt `false` ở production để quiz chỉ chạy ở worker (ưu tiên P0 không vượt process). |

`RetrievalConfig` (engine) dùng mặc định trong sản phẩm: `arms=(dense, lexical, structure, section)`, `recall_per_arm=20`, `fusion_limit=40`, `rerank_limit=20`, `seed_limit=8`, `context_tokens=2048`, `rrf_constant=60`, `neighbor_radius=1`, `context_expansion="neighbors"`, `accent_fallback=True`, `soft_deadline_ms=10000`. Cấu hình được **gắn với index**: nếu đổi config, encoder, reranker hoặc counter sau khi bind thì `retrieve` báo lỗi.

### 12.2 Bảng phiên bản

| Tầng | Hằng số | Giá trị |
|---|---|---|
| IDP | `PIPELINE_VERSION` | `idp-adaptive-hybrid-1.0` |
| Canonical | `CANONICAL_VERSION` / `PUBLISH_DECISION_VERSION` | `idp-canonical-1` / `idp-publish-decision-1` |
| Chunking | `CHUNKING_VERSION` | `idp-text-chunking-12` |
| Corpus | `CORPUS_VERSION` | `idp-text-rag-corpus-1` |
| Kế hoạch tìm kiếm | `PLAN_VERSION` | `idp-text-search-plan-5` |
| Retrieval | `RETRIEVAL_VERSION` | `idp-text-retrieval-2` |
| Packing | `CONTEXT_VERSION` | `idp-text-context-2` |
| QA | `qa-quick-1`, `qa-quick-2`, `qa-condense-1`, `qa-expand-1` | |
| Step | `qa-step-plan-1`, `qa-step-plan-2`, `qa-step-check-1`, `qa-step-turn-1` | |
| Judge / Quiz | `judge-entailment-1` / `quiz-job-1`, `quiz-item-4` (evidence trích dẫn), `quiz-item-5` (ID câu `[S1.1]`) | `-4`/`-5`: thêm luật ký hiệu toán (§9.5.4); khi evidence có bảng/hình, prompt thêm `_TABLE_RULE`/`_FIGURE_RULE` và schema có `table`/`figure` (§9.5.5) |
| Ký hiệu toán | `latex-allowlist-1` (`generation/contracts/latex_allowlist.json`) | Bản sao giống từng byte của Learning |

Tăng `CHUNKING_VERSION` hoặc đổi encoder làm mọi corpus cũ thành **stale**. `active_corpora` bỏ qua chúng (phục vụ qua canonical fallback) và worker dựng lại từ Canonical.

### 12.3 Kiểm thử

```powershell
# Engine (offline, model giả lập cho generation)
cd services/rag
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/generation

# Service AI (policies, SSE, quiz lifecycle, Postgres khi đặt AI_TEST_DATABASE_URL)
cd services/ai
python -m pytest -q
```

Benchmark IDP: `python -m tools.benchmark_idp` (trên `tests/fixtures/generated/`). Kiểm tunnel GPU: `python -m idp.verify_remote`.

### 12.4 Bất biến cần giữ khi sửa code

1. Không đưa block `held` hoặc child không `retrieval_eligible` vào embedding hay seed.
2. Không bỏ lần kiểm `authorize` thứ hai trong `TextRetriever.retrieve`.
3. Không cho model sinh trích dẫn ngoài enum. Không để model tự viết số trang hay tên tài liệu.
4. Không cộng điểm khác thang (dense + BM25 + reranker). Chỉ fuse theo thứ hạng.
5. Không cắt bên trong atom công thức, code, inline math hay tổ hợp dấu tiếng Việt.
6. Không sửa bundle tại chỗ. Muốn đổi thì dựng generation mới rồi đổi con trỏ.
7. Không log nguyên văn câu hỏi, câu trả lời hay quote. Chỉ lưu provenance dạng hash.

### 12.5 Việc còn mở

- Benchmark `QAS-06` trên GGUF thật chưa hoàn tất. Không được tuyên bố KPI chất lượng trả lời khi chưa chạy lại bộ vàng.
- Outbox relay từ Document (`services/document/app/worker.py` `relay_outbox_events`) đã đẩy `document.version.published`, `document.grant.changed`, `document.deleted` sang `POST /internal/v1/document-versions/{id}/index/build` & `/grant-invalidation` của `services/ai` (và `ai-worker` tự dựng/tải `/canonical` + tự phục hồi khi retriever lỗi).
- Quyết định `GD-02` và `GD-06` (`TutorConfig` / hành vi chống làm hộ và kiến thức chung) đã chuyển sang **`DECIDED (2026-12-13)` — đã đồng bộ code**; các mặc định còn lại (`GD-01`, `GD-03`, `GD-04`, `GD-05`, `GD-07`, bao gồm hiệu chỉnh `max_answer_words` theo âm tiết tiếng Việt) vẫn `PENDING`.
- Bộ lọc tiền-LLM `safety_blocked` cho học sinh đã được bổ sung ở lớp routing của AI Tutor; bộ phân loại/điều phối ngữ nghĩa sâu hơn theo LLM vẫn có thể mở rộng thêm. Sinh biến thể từ bài tập có sẵn đã có (§9.5.1); các hạng mục quiz còn mở xem §9.5.3.
- `chunk boundary = cost`, `passages`, `lexical_bridge`, `lexical_probe` vẫn là tùy chọn thử nghiệm, mặc định tắt.
