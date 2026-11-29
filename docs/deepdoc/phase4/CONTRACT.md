# DeepDoc — hợp đồng PDF Unified

Owner: RAG / IDP. Không thay HTTP API của Core, không migration database.

## Điểm vào

```python
from idp.pdf.service import DeepDocConfig, DeepDocService
from idp.publish import iter_retrievable_blocks, to_v1, from_v1

service = DeepDocService(DeepDocConfig(
    engine="unified", canonical_version=2,
    ocr_backend="auto", document_version="source-version-from-owner",
))
canonical = service.process_pdf(source_pdf, output_directory)
eligible_blocks = list(iter_retrievable_blocks(canonical))
legacy_compatible = to_v1(canonical)
```

PDF dùng engine `unified`, mặc định trả canonical v1 và cho phép yêu cầu v2. Thư viện, CLI và runtime job nhận engine PDF `unified`. Worker giữ đường `idp.ingest` cho các định dạng ngoài PDF. Trường `language` của job phục vụ đường nhập file ngoài PDF.

`ocr_backend="auto"` là mặc định. Native tốt đi thẳng qua trích xuất PDF. Với trang hoặc vùng cần OCR, `auto` thử `deepdoc-onnx` trước. Khi ONNX chưa có đủ chữ hoặc chưa đọc được cấu trúc, thử PaddleOCR-VL `v1.6` trên phạm vi chưa đọc được. Nếu có chữ dùng được thì ưu tiên tối đa hai crop mỗi trang. Nếu không có chữ dùng được thì thử lại phạm vi OCR ban đầu. `backend_by_page` chỉ áp dụng khi trang cần OCR. Chọn `deepdoc-onnx`, `marker` hoặc `paddle-vl` trực tiếp để chạy một backend. Kết quả và trạng thái review ghi trong `ocr_attempts.json` và `run_report.json`.

Đặt `DEEPDOC_ONNX_ROOT` trỏ tới checkout BookRAG có `rag/res/deepdoc/det.onnx`, `rec.onnx`, `layout.onnx` và `tsr.onnx`. Backend chạy trong tiến trình Python riêng. Nó dùng `.venv` của checkout nếu có, hoặc dùng đường dẫn `DEEPDOC_ONNX_PYTHON` khi được chỉ định. Python đó phải import được `deepdoc.vision`. Phiên inference chạy CPU với model có sẵn. Cùng ảnh, model và mã nhận dạng được ghi dấu để kiểm tra nguồn gốc và reuse cache.

ONNX giữ điểm nhận dạng chữ gốc. Các chuỗi có dấu hiệu dính số hoặc dính từ được giữ để review, kể cả điểm model cao. Vùng bảng chỉ dựng HTML khi gán được từng dòng chữ vào đúng một hàng và cột. Ô gộp hoặc lưới mơ hồ vẫn cần review. HTML bảng và LaTeX do model sinh chưa đủ điều kiện tự vào index.

Dựng lại image CPU `lumi-rag-paddle:phase4` từ `Dockerfile.phase4-models` để có worker trả đúng danh tính pipeline. `--timeout-seconds` giới hạn cả tài liệu. `--profile HYBRID` cho tối đa 1.200 giây cả tài liệu và 300 giây mỗi lượt OCR.

Trên máy thử ngày 19/11/2026, PaddleOCR-VL 1.6 trên RTX 3050 Laptop 6 GiB không trả kết quả trang 87 SGK Toán 10. Lượt CPU trong Docker cũng bị OOM với giới hạn 7 GiB. Nhánh PDF scan cần môi trường đủ bộ nhớ và được xác nhận bằng một lượt parse thực tế.

## Canonical v2

`schema_version="idp-canonical-2"` có source SHA256, document version và nguồn của version, policy/version/fingerprint, page inventory, đầy đủ candidate inventory, cấu trúc học thuật và L1 theo allowlist `idp-evidence-json:1`/contract 11.

L1 **được tham chiếu, không nhúng**: `l1_payload=null`, `l1_sha256` băm đúng byte của `extraction.json`, `l1_ref="extraction.json"` là **tên file nằm cạnh** `canonical.json` (không chứa đường dẫn, nên cùng đầu vào cho cùng canonical dù ghi ở thư mục nào). Đọc canonical từ đĩa bằng `idp.publish.load_canonical(path)`; `json.loads` trần rồi gọi `iter_retrievable_blocks` sẽ fail closed với thông báo hướng dẫn. Không đọc được hoặc lệch băm → `ValueError`. Di chuyển thì giữ cặp file cùng thư mục (commit manifest của runtime đã gồm `extraction.json`). Canonical có L1 nhúng dùng cùng bộ kiểm tra phiên bản publication. `project_v2(..., l1_ref=None)` vẫn nhúng L1 cho caller không có nơi lưu bền. Nếu owner chưa cung cấp version, dùng content SHA và ghi rõ `version_identity_basis="content_sha256"`; không giả làm version database.

Mỗi block có identity source/region/candidate/raw-candidate/evidence; text, structured content, bbox/polygon, producer, confidence và origin. Hệ tọa độ mới là `pdf_display_pt`. Source geometry của v1 nhập vào giữ `unknown`, không suy đoán từ kích thước ảnh.

Ba trường độc lập:

| Trường | Ý nghĩa |
|---|---|
| `index_role` | `primary`, `alternative`, `context_only`, `excluded` |
| `verification_status` | Mức bằng chứng thực tế; không đồng nghĩa retrieval eligibility |
| `retrieval_eligible` + `retrieval_block_reasons` | Kết quả PublishPolicy sau quality gate, nguồn, conflict, duplicate và page routing |

`source_preserved` chỉ nói văn bản được giữ theo nguồn, không chứng nhận nội dung tài liệu đúng về mặt kiến thức. OCR confidence không phải lexical proof. `proof_verified` cần proof thật trong trace. Model description là `model_inference`; không thành source caption/transcription. HTML table/LaTeX chưa được xác minh giữ `structure_unverified`, có conflict giữ `conflict_unresolved`.

Confidence không do backend cung cấp được giữ `None` ở L2. Contract acquisition cũ dùng 0 kèm `recognition_confidence_available=False`; không lấy layout score thay recognition score. Table HTML có merged cells nhưng không có cell bbox thì ghi `cell_geometry="unavailable"`. Native cell locations/topology vẫn được giữ; topology OCR khác native tạo alternative/review, không ghi đè native.

## Biên publication duy nhất

`iter_retrievable_blocks(canonical)` validate trước khi yield bản sao, theo thứ tự ổn định. Validator kiểm tra allowlist field/schema, policy fingerprint, L1/source hash, đầy đủ candidate inventory/thứ tự, role/status/evidence/provenance, text/structured payload/geometry và confidence khớp L1; tính lại quality reasons và eligibility. Chỉ sửa cờ rồi tính lại integrity hash không vượt qua kiểm tra này.

`PublishPolicy(version="idp-publish:3", min_ocr_confidence=.80)` cho PDF hiện tại:

- Confidence dưới .60 luôn bị chặn; .60–.80 chờ review theo default.
- Alternative, context-only, legacy unknown, model inference và unresolved conflict không được index.
- Không có evidence hoặc page bị review/blank thì không publish.
- OCR/table/formula chưa xác minh, ambiguous overlap hoặc quality gate unresolved vẫn bị chặn dù confidence cao.
- Native/OCR overlap và duplicate primary cùng vùng không vào retrieval hai lần; raw evidence không bị xóa.
- Bảng **native** dạng `RULED`/`FILLED_CELLS` được index như một block `origin=STRUCTURE`, `index_role=primary`, status vẫn `structure_unverified`. Text là tuyến tính hoá theo hàng (`" | "` giữa ô, xuống dòng giữa hàng) của **đúng** source span native đã gán vào ô; topology/header không được coi là đã xác minh. Bảng OCR/model, `TEXT_ALIGNMENT`, công thức và hình vẫn bị chặn như cũ.

`PublicationPolicy(version="pdf-publication:7")` đi cùng `idp-publish:3`. PDF canonical v2 được tạo với các policy `pdf-publication:2–6` cần xuất lại trước khi dùng validator hiện tại.

- Header/footer chạy lặp (≥3 trang, cùng chữ ký, vùng trên 15%/dưới 10%) và số trang → `PAGE_FURNITURE`, không publish; vẫn ở L1. Lần xuất hiện ở trang 1 được nhận theo chữ ký của các trang sau.
- Ô bảng native đã được publish thành bảng → mảnh text tương ứng `TABLE_CELL_FRAGMENT`. Bảng thừa hưởng mọi lý do chặn của text nguồn của nó (trang review, native nghi vấn…). Bảng mà verifier báo lỗi ngoài phạm vi topology thì không publish và ô vẫn là text.
- `independent_agreement`: khi các dòng OCR (họ độc lập, cùng một artifact) gắn vào vùng native ghép lại **trùng khớp** text native sau NFC + bỏ khoảng trắng, candidate **native** được publish dù trang bị nghi (lớp chữ ẩn, glyph). OCR không bao giờ thay text nguồn; lệch thì vẫn review.
- Trang chỉ coi là "lớp chữ ẩn" khi ≥50% ký tự hiển thị dùng render mode 3/7 (`PageSignals.hidden_text_ratio`), không còn theo "có ít nhất một toán tử".

### Cập nhật theo IDP full audit (2026-11-18)

Các quy tắc dưới đây được giữ trong cấu hình Unified hiện tại.

- **Profiling (IDP-001):** trang và block dùng chung `idp.pdf.profiling.text_health`. Khoảng trắng bố cục (`\n`, `\t`, `\r`, `\x0b`, `\x0c`) không còn bị coi là glyph hỏng. Trước đây mọi block native nhiều dòng bị đẩy sang OCR vùng. Các ký tự điều khiển khác (`\x00`, `\x1c`…), U+FFFD và vùng private-use vẫn bị coi là nghi vấn.
- **Lớp chữ ẩn trong Form XObject (IDP-017):** tỷ lệ render mode 3/7 được đếm cả trong form gọi bằng `Do`, tối đa độ sâu 8.
- **`pdf-routing:2` (IDP-006):** khi trang `native_plus_region_ocr` không có OCR backend, trang chuyển sang `native_only` với lý do `REGION_OCR_UNAVAILABLE`, và các vùng chưa đọc vẫn được ghi trên plan. Text native ngoài vùng vẫn qua các kiểm tra publication như cũ. Trang `ocr_page` thiếu OCR vẫn là `review`.
- **`pdf-publication:5` (IDP-004, IDP-005):** chỉ áp dụng trên trang route `ocr_page`, tức lớp chữ native không dùng được hoặc không có:
  - Dòng OCR khớp **chính xác** một vùng native vẫn chỉ là bằng chứng `independent_agreement` cho native.
  - OCR **lệch** native trở thành observation OCR riêng, giữ confidence, và được publish là `ocr_unverified` nếu đạt ngưỡng confidence. Native lệch vẫn bị giữ lại. Trên các route khác, OCR vẫn không thay text nguồn.
  - Hai OCR được coi là trùng khi cùng vùng (IoU ≥ 0.5), hoặc chồng lấn > 20% kèm text giống nhau (Jaccard từ ≥ 0.5, hoặc chứa ≥ 90% với ≥ 4 từ). Bbox của các đoạn kề nhau trên scan nghiêng không còn loại nhau.
- **Cô lập lỗi theo trang (IDP-003):** `DeepDocConfig.page_isolation=True` (mặc định). Lỗi OCR của một trang ghi route:
  - `review` + `OCR_FAILED:<Lỗi>` nếu là trang scan.
  - `native_only` + `REGION_OCR_FAILED:<Lỗi>` nếu là trang native có vùng.

  Lỗi được ghi vào `report.json.failed_pages=[{"page","error","stage"}]`. Ngân sách, deadline, huỷ, `MemoryError` và lỗi lập trình vẫn làm hỏng cả job.
- **Ngân sách theo trang (IDP-002):** `budget_mode="per_page"` (mặc định) nâng `max_total_pixels`/`max_calls` theo số trang trong phạm vi, có trần `max_total_pixels_cap` (4 Gpx) và `max_calls_cap` (10 000). `"absolute"` giữ giá trị cố định cũ. Giá trị hiệu lực ghi ở `run_report.json.budget`. Render trúng cache không bị trừ ngân sách (IDP-010).
- **Báo cáo trung thực (IDP-008, IDP-009):** `report.json` không còn hard-code. Nó có `failed_pages`, `status` (`SUCCESS`/`REVIEW`), `status_reasons` (`FAILED_PAGES`, `REVIEW_PAGES`, `PARTIAL_PAGES`, `WITHHELD_CONTENT`) và `publication`:
  - `published_chars`, `withheld_chars`, `withheld_chars_ratio`, `withheld_chars_by_page`.
  - Phần bị giữ có chủ đích (furniture, mảnh ô bảng, trùng lặp, ngữ cảnh không phải text, native được OCR thay trên `ocr_page`) không bị tính.
  - `withheld_review_ratio=0.10` là giá trị khởi đầu, **chờ owner chốt** (câu hỏi Q3 của audit).
  - `audit_canonical` nhận `trusted_parsers` suy ra từ block native được giữ nguyên/đồng thuận, nên PDF native sạch đạt `production_pass`.
- **Một dạng v1 (IDP-014):** `project_v1` và `to_v1` dùng cùng `block_id = digest([region_id, candidate_id])`, cùng tập trường `source_evidence` (`region_id`, `candidate_id`, `source_sha256`, `document_version`, `verification_status` theo từ vựng v1, `coord_space`) và cùng page `review` flags. **Đổi so với trước:** `block_id` của unified v1 không còn là `pdf:text:<page>:<n>`.

Chưa làm vì cần owner, dữ liệu hoặc môi trường:
- v2 chỉ phát candidate được chọn và `retrieval_view` (IDP-013) là đổi hợp đồng "đầy đủ candidate inventory".
- Deskew (BL-13).
- Hardening `docker run` (IDP-019) cần Docker daemon để kiểm chứng.
- Golden set (IDP-016), công thức (IDP-022), tách package (IDP-020).

### Cập nhật theo review nội dung benchmark (2026-11-18)

Cấu hình hiện tại dùng `pdf-quality-gate:3` và `pdf-layout:3`. [Số đo trước đợt dọn PDF](../benchmarks/content-quality-fixes/README.md).

- **Phạm vi finding (`pdf-quality-gate:3`, `idp.pdf.native.scoping`):** finding font/glyph không còn áp cho mọi region của trang. Finding cấp font chỉ ảnh hưởng block có chứa ký tự bị trích sai (`raw_extracted_text`, ToUnicode, hoặc byte mã). Nếu không block nào chứa → vẫn áp toàn trang. Code use đã được inspector `VERIFIED` thì hết nghi. Profiling dùng cùng quy tắc để chọn vùng `NATIVE_GLYPH_OR_ENCODING`.
- **Ký tự pdfium không gán được:** chồng lên block nào → finding `PDF_SECONDARY_TEXT_UNASSIGNED` cấp REGION cho các block đó. Nằm ngoài mọi block → `PDF_SECONDARY_TEXT_OUTSIDE_NATIVE_BLOCKS` cấp PAGE, **không** chặn text native.
- **Glyph TeX (`idp.pdf.native.glyph.tex`):** font toán TeX không có ToUnicode khiến Poppler/PDFium trả byte mã (`′`→`0`, `∫`→`Z`, ngoặc lớn → `\x12`). Tên glyph trong `/Encoding /Differences` của font là bằng chứng nguồn. Sửa chỉ khi font name pdfium chọn đúng một encoding và vị trí trong từ Poppler xác định được (chuỗi ký tự pdfium trong ô từ khớp đúng từ, hoặc số ký tự fallback bằng số glyph). Hợp đồng mới `DeepDocGlyphNameProof` nằm trong `DeepDocEvidence.glyph_proofs`; candidate được chọn có status `proof_verified`. Không định vị được → `PDF_TEX_GLYPH_NAME_UNRESOLVED` cấp REGION (block bị giữ). Mảnh delimiter nhiều tầng (`parenlefttp`/`ex`/`bt`…) không có trong bảng nên block chứa chúng vẫn bị giữ.
- **`pdf-layout:3`:** khi v2 không thấy cột, bỏ các dòng đứng một mình trong hàng (tiêu đề "Bài tập 10: …" vắt qua rãnh) rồi tìm cột lại, yêu cầu mỗi cột ≥ 3 box và ≥ 2 hàng ghép đôi. Các dòng đó thành rào chắn giữa các băng. Nếu còn box bắt đầu ở lề tiêu đề bên trong cột (Poppler gộp tiêu đề với công thức) thì giữ thứ tự v2.

`publication_inputs` giữ routing/policy dùng khi xuất bản để validator tính lại quyết định. Integrity SHA là kiểm tra toàn vẹn, **không phải chữ ký hay xác thực người gửi**. Artifact phải đến từ pipeline/nguồn lưu trữ được tin cậy. API này không chứng thực một L1 do bên ngoài tự tạo hoặc tự viết lại toàn bộ.

`to_v1()` tạo v1 từ eligible blocks; text/Markdown bị chặn không nằm trong output đưa cho legacy chunker. `from_v1()` giữ văn bản cũ để audit nhưng tất cả excluded/legacy_unknown; không tạo L1, fake proof hay region location. Cần re-acquisition trước khi publish.

## Acquisition và verification

AdvancedBackend → StructuredAcquisitionResult → BackendAcquirer/OcrAcquirer → ResourceLedger → EvidenceMerger → PreparedExtraction → finalize. Không có pipeline finalize riêng cho từng model.

`acquisition_verifier(result, capabilities=...)` cho phép completed acquisition được đưa qua `IdpVerificationRuntime` và cùng ledger để append alternative vào đúng nguồn/vùng. Không chạy model lần hai, không đổi source/raw candidate, không tự gắn proof/agreement. Đây là explicit reread admission, chưa phải quy trình tự động chứng minh hai model đồng thuận.

Transport giới hạn CPU/RAM/deadline/output size, mount request tạm và cache model; không mount repo hoặc Docker socket. `finally` force-remove container theo tên riêng. Failure ghi diagnostic và không nhận output. Nếu Docker engine không đáp ứng để cleanup, phát warning chứa đúng container name để vận hành xử lý; không tuyên bố đã cleanup thành công.

## Downstream và quyền truy cập

Nhánh PDF Unified đã gỡ FormulaNet chạy theo crop, layout Paddle độc lập và session Docker dành riêng cho chúng. Công thức native và kiểm tra LaTeX từ PaddleOCR-VL tiếp tục đi qua cổng bằng chứng hiện có.

`retrieval.canonical_harness` là harness local, không phải production RAG Service. Nó dùng `chunking.chunking.chunk_text`, validator hiện có, SQLite thật và `search.retrieval_lexical.FieldedBM25` thật. Token budget của harness là token BM25, không giả làm embedding tokenizer. Index chỉ nhận eligible blocks qua API publication; không lưu L1/alternative trong SQLite.

Chunk giữ source SHA/document version/page/region/candidate/evidence, source offsets và source references. Question stem/options/shared instructions được gom cùng unit; partial question bị giữ lại nếu thiếu block đã được publication duyệt. Ngoại lệ (2026-11-18): nhóm có `status == "needs_review"` chỉ là phỏng đoán nhóm chưa xác minh (ví dụ thư/công văn có token "A."/"4" giống phương án), nên khi nhóm đó thiếu block thì các block đã được publication duyệt vẫn được index như văn bản rời, không mang `question_id`. Bổ sung (2026-11-21): nếu block bị thiếu là block **bị giữ** (held: chưa xác minh hoặc vùng chưa phiên âm), các block còn lại của nhóm `needs_review` được index thành **một** unit mang `question_id` và `question_incomplete: true`, không rã thành mảnh rời. Nhóm `grouped_source` thiếu block vẫn bị giữ lại toàn bộ.

Khoảng trống (legacy canonical v1, 2026-11-21): vùng Equation/Table/text được phát hiện nhưng không phiên âm (hết budget, vượt pixel limit, unresolved, OCR recovery bất đồng/complex) được đánh dấu bằng block placeholder **bị giữ**, không có text, đặt đúng vị trí đọc; mã cấp trang tương ứng (`REGION_LOSS_CODES`) chỉ là advisory khi có block sở hữu cùng mã, nếu không cả trang bị giữ (fail closed). Canonical cũ nâng cấp bằng `idp.canonical.materialize_region_gaps(document)` (idempotent). Block retrievable mang `after_held`/`before_held`; chunk mang `held_gap_before`/`held_gap_after` (văn bản bị giữ nằm ngay trước/sau đoạn trích) và không bao giờ nối qua khoảng trống. Harness nhận `policy` (`"block"` mặc định, `"page"`); `block_scoped_codes` chỉ có nghĩa với `"page"` và kéo theo policy đó, truyền cùng `policy="block"` là lỗi. `citation_index()` cho phép resolve nhiều hit mà không audit lại tài liệu. Related structure metadata chỉ chứa source identity/status, không đưa model description vào text.

Cross-read (legacy canonical v1, 2026-11-21, `idp/structured/cross_read.py`): block Equation/Table từ structured region chỉ có `text` khi có đối chiếu chéo, ghi bằng cờ info: `FORMULA_OCR_AGREED` (khung LaTeX khớp dòng OCR chủ, chỉ cho phép nhầm lẫn một chiều đã biết; mọi chỉ số trên phải để lại dấu vết trong OCR) → tầng `verified`; `FORMULA_OCR_CONSISTENT` (gần khớp) và `TABLE_CELLS_AGREED`/`TABLE_CELLS_PARTIAL` (hai lần đọc ô đồng ý; ô bất đồng hiển thị `?`) → tầng `scored`. Text của công thức là LaTeX gốc, đặt ngay sau dòng chủ; dòng chủ gần như chỉ là công thức đó bị giữ với `FORMULA_LINE_SUPERSEDED` và không tính là khoảng trống. Chỉ số dưới, dấu phẩy trên, gạch trên không được kiểm chứng (OCR không thấy). Canonical cũ nâng cấp bằng `cross_check_structured(document)` (idempotent). Tầng tin cậy: block retrievable và chunk mang `verification` (chunk lấy tầng yếu nhất trong các block được trích); `min_verification` (`"scored"`/`"verified"`/`"trusted"`) trên toàn bộ API harness loại block yếu hơn và coi như khoảng trống. Nhóm `needs_review` giữ `question_id` nhưng không bị ép thành một chunk nguyên khối; chỉ `grouped_source` là nguyên khối. Bộ nhóm câu hỏi `idp-questions-8` coi tiêu đề mục đánh số toàn chữ hoa và nhãn hoạt động SGK (Ví dụ, Luyện tập, Vận dụng, HĐ…, so khớp không dấu) là ranh giới, không phải câu hỏi.

`LocalRagIndex(path, *, page_fusion=False, bridge_seeds=0)`: hai tùy chọn xếp hạng thử nghiệm, mặc định tắt nên thứ tự cũ giữ nguyên. `page_fusion` gộp RRF (k=60) thứ hạng chunk với thứ hạng BM25 của cả trang chứa nó; `bridge_seeds` (0..4) thêm bước truy vấn lần hai bằng từ hiếm của hit đầu (`search/retrieval_bridge.py`). Cả hai chỉ dùng thống kê của tập đã được cấp quyền. `RetrievalConfig.bridge_seeds` (mặc định 0) thêm cùng bước này làm arm `lexical_bridge` trong RRF. Số đo nằm ở báo cáo benchmark công khai 18/11/2026; kết quả trái chiều nên chưa bật mặc định.

Đường PDF đã bỏ `ocr_compose`, đọc lại token Tesseract, ghép dòng Tesseract, lọc halftone và shadow.

Kết quả PaddleOCR-VL được giữ làm bằng chứng và để review. Backend chưa có confidence nhận dạng đáng tin cậy, vì vậy các block scan của model chưa đủ điều kiện vào index. LaTeX và HTML bảng từ model tiếp tục cần xác minh cấu trúc.

`LocalRagIndex.retrieve(..., actor, access_check, scope_source_ids=None)` bắt buộc current-access callback trả đúng `True`. Exception, giá trị truthy khác `True` hoặc thiếu actor đều fail closed. Kiểm tra quyền xảy ra trước khi load nội dung và tính BM25 statistics. Scope/class filter không cấp quyền. Callback production phải do service sở hữu quyền tài nguyên cung cấp; harness không tự triển khai quyền lớp học.

`resolve_citation(hit, canonical)` kiểm tra lại eligible source, document version, IDs, bbox/evidence, offsets và toàn bộ text khớp các source spans; không nhận nội dung tự chèn thêm. Nó là kiểm tra attribution, không thay thế authorization của caller.
