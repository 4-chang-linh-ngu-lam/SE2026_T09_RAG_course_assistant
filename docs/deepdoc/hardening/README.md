# DeepDoc unified — hardening sau Phase 1 (2A–5)

Ngày: 2026-11-18 · Phạm vi: `services/rag/idp` (đường PDF unified), `services/rag/tests/test_unified_hardening.py`.
Hợp đồng canonical v2 cập nhật tại [phase4/CONTRACT.md](../phase4/CONTRACT.md).

## Đã sửa (có test hồi quy)

| Mã | Vấn đề | Sửa | Test |
|---|---|---|---|
| F1 | bbox tràn mép trang 3 pt làm sập cả tài liệu | Một chính sách duy nhất `pdf/native/geometry.clip_to_page` áp cho native (block/line/word) và OCR; diagnostic `PDF_BBOX_CLIPPED` / `PDF_TEXT_OUTSIDE_PAGE`. `finalize` vẫn từ chối bbox ngoài trang đến từ nơi khác. | `test_clip_to_page_policy`, `test_text_bleeding_past_page_edge_does_not_fail_document` |
| F2 | Scan có lớp OCR ẩn công bố 0 block | `hidden_layer_suspect` theo tỉ lệ ký tự ẩn ≥ 50%; trạng thái `independent_agreement` khi OCR họ độc lập khớp chính xác text native (NFC, bỏ khoảng trắng) → publish candidate native; lệch → review. | `test_hidden_layer_ratio_not_any_operator`, `test_scan_with_agreeing_hidden_layer_is_published`, `test_scan_with_disagreeing_hidden_layer_stays_in_review` |
| F3 | Bảng bị băm thành block "x", "1", "2"… | Bảng native `RULED`/`FILLED_CELLS` → một block `Table` (v1: `table_html`, `table_cells`, `table_shape`; v2: block `STRUCTURE` primary, `structure_unverified`, có thể truy xuất và trích dẫn). Mảnh ô bị giữ lại (`TABLE_CELL_FRAGMENT`). | `test_ruled_table_is_one_v1_table_block`, `test_ruled_table_is_retrievable_and_citable_in_v2` |
| F4 | Header/số trang được công bố | `PAGE_FURNITURE` cho HEADER/FOOTER/PAGE_NUMBER (thêm nhận diện footer lặp và header trang 1). | `test_running_header_footer_and_folio_are_not_published` |
| F5 | v2 nhúng L1, 275 MB, RSS > trần worker | L1 tham chiếu bằng `l1_sha256` + `l1_ref` (tên file cạnh canonical; đọc từ đĩa qua `load_canonical`); serialize một lần; validate một lần mỗi integrity digest; v2 ghi JSON gọn; commit manifest gồm `extraction.json`. | `test_v2_references_l1_instead_of_embedding_it`, `test_validation_cache_never_hides_a_mutation` |
| F6 | Mọi dòng văn xuôi có "=" thành MATH, cạn ngân sách | Chỉ dòng `_compact` mới thành vùng MATH; thêm ngân sách theo trang (`PDF_NATIVE_MATH_PAGE_LIMIT`). | `test_formula_cue_in_prose_is_not_a_math_region` |
| Perf | O(n²) toàn tài liệu, pdfplumber parse mọi trang | Chỉ mục theo trang trong `merge`, `profiling`, `assess_publication`, `PublishPolicy.decide`; pdfplumber chỉ chạy trên trang có path vector (pypdfium2); guard `validate_idp_contracts` lặp + cache theo kiểu và theo định danh object frozen (xoá sau mỗi job). | toàn bộ suite |
| Retry | Retry DPI ×1,5 vô tác dụng khi `max_pixels` đã chặn | Bỏ qua retry, ghi `RETRY_RENDER_SCALE_CAPPED`. | `test_retry_only_when_render_scale_can_increase` |
| F8 | Mặc định engine lệch giữa thư viện và runtime | `DEFAULT_PDF_ENGINE` + `resolve_engine` dùng chung. | `test_request_compatibility_and_profiles` |
| F11 | Guard runtime thay kiểm tra tĩnh | Thêm test AST: không module `idp` nào import `parser`. | `test_no_idp_module_imports_parser` |
| F12 | Nguồn OCR ghi cứng `tesseract`; `spike.py` trong gói | Lấy tên producer thật; `spike` → `tools/native_spike.py`. | `test_phase1` |

## Phase 3 — tương đương legacy cho scan

`idp/ocr/backends/legacy.py`: `LegacyHybridTransport` chạy đúng mã legacy (`tesseract_marker`: hOCR, khôi phục vùng, layout detector tuỳ chọn như PP-DocLayout) trên ảnh do engine unified render, trả envelope `deepdoc-model-result:1`; `AdvancedBackend` chuyển thành `StructuredAcquisitionResult` với **confidence Tesseract thật** (chỉ tin trường này cho backend `legacy-hybrid`). Đăng ký trong registry mặc định (`ocr_backend="legacy-hybrid"`; `auto` ưu tiên khi chỉ cần TEXT). Nhóm câu hỏi chạy trên record hợp nhất như mọi nguồn khác.

Chưa có: `math_context` / `question_context` / `region_windows` của legacy cần VLM cục bộ (llama.cpp) — chưa nối vào unified.

## Phase 4 — cutover

`idp/pdf/cutover.py` tổng hợp `shadow_diff.json` (đã thêm `shingle_jaccard` 5-gram) và áp `ShadowGate` (số tài liệu, tỉ lệ lỗi unified, độ phủ ký tự, độ trùng nội dung, tỉ lệ trang review). Ngưỡng là giá trị khởi điểm để owner duyệt, **không** phải tiêu chí đã đo.

**Chưa cutover**: `DEFAULT_PDF_ENGINE` vẫn `legacy`, đúng [rollout-and-rollback.md](../phase5/rollout-and-rollback.md) (cần corpus thật + phê duyệt).

## Phase 5 — dọn dẹp: phần bị chặn có chủ đích

`tests/phase1-idp-source.json` khoá SHA-256 của 57 module legacy (`ocr/`, `orchestration/`, `structured/`, `canonical.py`, …) để legacy — đường mặc định — không đổi trước cutover. Gộp worker/preflight/helper và phá vòng import trong các module này phải làm **sau** cutover, kèm cập nhật khoá băm đó.

## Số đo (máy dev Windows, Python 3.12, Poppler 26.09, không OCR)

PDF tổng hợp 40 dòng/trang, cùng máy, trước/sau:

| Tài liệu | Trước | Sau |
|---|---|---|
| 50 trang v2 | 35,4 s, 252 MB | 9,5 s, 277 MB |
| 200 trang v1 | 116,5 s, 623 MB | 24,2 s, 598 MB |
| 200 trang v2 | 165,0 s, 738 MB, canonical 43 MB (sau bỏ nhúng L1) | 25,6 s, 599 MB, canonical 10,9 MB |

Số đo tương đối trên tài liệu tổng hợp, không phải benchmark corpus thật. Test suite: 287 pass; 11 golden `parser:*` lỗi sẵn từ trước (snapshot gói `parser/` gốc, không bị sửa).

## Kiểm chứng OCR thật (image `lumi-rag-phase5:local`, Tesseract 5.3.0 eng+vie, Poppler 22.12)

Toàn bộ `tests` + `colab/tests` trong container, mã nguồn mount read-only: **333 pass**, 1 skip (DOCX binding), 2 xfail.

Lượt đầu với OCR thật phát hiện ba lỗi, cả ba đã sửa:

1. `l1_ref` tuyệt đối làm canonical phụ thuộc thư mục output → tên file tương đối + `load_canonical(path)`.
2. Chữ ký `write_json` bị đổi → khôi phục `(path, value)`.
3. **Unified đọc scan kém hơn legacy.** Trên `scan.pdf` (ảnh 72 dpi), cùng Tesseract, cùng 1200×1800 px: PDFium/MuPDF phóng ảnh kiểu khối → "Phage…", "numiner"; Poppler làm mịn → đúng. Sửa: `pdf/render.render_for_ocr` — khi một ảnh raster chiếm ≥ 50% trang và thô hơn độ phân giải đích, render ở độ phân giải gốc của ảnh rồi thêm bước `resize` bicubic (được băm trong `ImageFrame` như mọi transform, toạ độ OCR vẫn ánh xạ đúng về PDF pt). Chiến lược nằm trong khoá cache render (`ocr-smooth-upscale:1`).

Kết quả trên `scan.pdf`, đáp án lấy từ `tests/fixtures/generate.py`, không lấy từ text của PDF:

| Lane | Trước khi sửa render | Sau khi sửa |
|---|---|---|
| unified `tesseract` | "Phage…" (conf 0,87, đã publish dù sai); "…numiner 1." (0,63, review) | Đúng cả hai dòng, conf 0,965 / 0,966, đều publish |
| unified `legacy-hybrid` | Giống dòng trên | Đúng cả hai dòng, conf 0,959 / 0,960 |
| shadow (legacy fast vs unified) | Jaccard 0,27, char ratio 0,59 → cổng cutover trượt | `identical_text`, Jaccard 1,0 → cổng đạt |

Test giữ hồi quy: `test_coarse_scan_is_rendered_native_then_smoothly_upscaled`, `test_high_resolution_scan_is_rendered_directly`, `test_real_ocr_reads_coarse_scan_like_legacy` (chạy khi có Tesseract), `test_phase3::test_same_pixels_legacy_tesseract_accuracy` (nay đưa cho legacy đúng ảnh OCR của unified và yêu cầu CER = 0).

Lưu ý còn đúng: confidence OCR ≥ 0,80 không bảo đảm đúng chữ (trước khi sửa, dòng "Phage" conf 0,87 đã được publish).

## Chưa kiểm chứng

PaddleOCR và Marker chưa chạy thật trong lượt này: chưa được ghi PASS cho hai backend đó. Cổng cutover đạt ở đây chỉ là 1 tài liệu tổng hợp, **không** phải căn cứ cutover. Mới thử 1 fixture tổng hợp; chưa thử sách scan thật, lớp OCR ẩn sai trên tài liệu thật, hay bảng/công thức thật.

## Thử trên sách thật: SGK Toán 10 Tập 1 (106 trang, scan không có lớp text)

- File: `D:\download\SGK - Toán 10 - Tập 1 - Chương trình mới.pdf` (18,9 MB, 106 trang, ảnh JPEG ~100 dpi mỗi trang, không có text layer).
- 3 trang đầu (`--pages 1-3`): 20 s, OCR tiếng Việt đọc đúng dấu ("BỘ GIÁO DỤC VÀ ĐÀO TẠO", "HƯỚNG DẪN SỬ DỤNG SÁCH"), conf đa số 0,92–0,97.
- Lỗi thật thấy được: trang 1 (bảng bản quyền/ISBN) bị đọc thành chuỗi số `5\t1\t2\t1…`, conf 0,56 → bị giữ lại đúng cách (`OCR_LOW_CONFIDENCE`). Một số lỗi dấu nhỏ ("Me đầu", "Kién thức", "lĩnh") vẫn có conf ~0,96 → confidence không bảo đảm đúng chữ.
- Toàn sách chạy với mặc định lần đầu dừng ở `BudgetExceeded` (24 trang): mỗi trang render ~4,0 Mpx, ngân sách mặc định 100 Mpx chỉ đủ ~25 trang. Đây là giới hạn cấu hình, đã thêm `--max-total-pixels`.
- Lần kế tiếp dừng ở `OCRTimeout` (25 trang): deadline mặc định 180 s. Đã thêm `--timeout-seconds`.
- Thêm CLI: `--pages`, `--max-total-pixels`, `--max-calls`, `--timeout-seconds`.

### Kết quả sau khi sửa (SGK Toán 10, đủ 106 trang)

- **Lỗi thật tìm được:** `ocr/backends/tesseract.parse_tsv` đọc TSV bằng `csv` mặc định. Một từ OCR là đúng ký tự `"` mở một trường có dấu nháy kép, nuốt toàn bộ các dòng sau thành một block (52 dòng TSV làm text, đã được publish khi conf đạt). Sửa: `csv.QUOTE_NONE` (Tesseract không bao giờ nháy trường). Test: `test_tsv_word_that_is_a_quote_does_not_swallow_the_page`.
- Chạy lại toàn sách: 106 OCR calls, 751 s, 2.934 block publish, 0 trang review, không còn tab trong text, block dài nhất 101 ký tự.
- Median conf block publish 0,949. Công thức toán OCR còn nhiễu (ví dụ `B.S=Ÿ?`); các dòng toán khác đọc được.
- Suite trong container OCR: 334 pass.

## Rà soát chất lượng/hiệu năng OCR (đo trên trang chép tay)

Bộ đo: 3 trang SGK Toán 10 chép tay từ ảnh (trang 3 văn xuôi; 23 khung màu, chữ trắng nền màu, watermark, 2 cột; 87 toán + bảng). Chỉ số: word recall/precision (NFC, không phân biệt hoa thường, không phụ thuộc thứ tự) — sai một dấu là trượt cả từ.

| Thử nghiệm (mô hình fast có sẵn trừ khi ghi khác) | Recall | s/trang |
|---|---|---|
| Cũ: `vie+eng`, ảnh màu, không `--dpi` | 0,890 | 3,3 |
| `vie` | 0,929 | 2,3 |
| `vie` + xám/auto-contrast | 0,944 | 1,7 |
| `vie` + xám + `--dpi` thật | **0,959** | 1,8 |
| `vie+eng` + xám + `--dpi` | 0,904 | 2,5 |
| tessdata_best `vie` (+ xám + dpi) | 0,930 | 4,0 |
| 150 / 250 / 300 dpi, Lanczos, Sauvola/adaptive threshold, psm 1/4/6 | ≤ 0,949 | — |

Đã áp dụng: `language="auto"` (thăm dò → `vie` cho tài liệu tiếng Việt), bước `tone` (xám + auto-contrast) ghi trong `ImageFrame`, `--dpi` lấy từ frame, gom dòng → đoạn theo layout Tesseract cho trang chỉ có scan, nhận diện số trang/header lặp trên trang OCR (`pdf-publication:4`), báo lỗi khi Tesseract không ra TSV (thiếu `configs/tsv` trong thư mục model), OCR song song theo trang (`ocr_workers`, `OMP_THREAD_LIMIT=1`).

Kết quả cuối (toàn sách 106 trang, cùng máy, 6 CPU):

| | Trước | Sau |
|---|---|---|
| Recall văn bản **được công bố** (3 trang chép tay) | 0,856 | 0,940 |
| Precision | 0,895 | 0,921 |
| Thời gian | 751 s | 109 s |
| Block công bố | 2.934 (mỗi dòng một block) | 1.280 (đoạn) |
| Chunk RAG (harness) | 2.545, trung vị 44 ký tự | 1.003, trung vị 74 ký tự |
| Số trang lọt vào nội dung | 2 | 0 |

Suite: local 270 pass; container OCR thật 341 pass.

Lượt bổ sung Paddle GPU (2026-11-18): CUDA thật trên RTX3050 đã chạy; layout ba trang87/86/88 và FormulaNet_plus-S hai crop trang87 đã đo. Session giữ model, crop có giới hạn pixel/provenance, ngân sách GPU và OOM fallback đã nối opt-in; mặc định CPU/legacy giữ nguyên. Lượt hồi quy mới348 PASS,1 SKIP,2 XFAIL. Công thức phức tạp vẫn sai LaTeX, giữ chưa xác minh; không coi GPU chạy được là độ chính xác đã đạt. [Báo cáo GPU, số đo và cách chạy](../gpu-paddle/README.md).

Còn lại (không sửa được bằng tinh chỉnh Tesseract): lỗi dấu mũ chồng thanh (`bất→bắt/bát`, `nhất→nhát`, `ẩn→ẳn`) trên scan ~100 dpi; khung 2 cột bị đọc ngang qua cả hai cột (cần layout detector, ví dụ PP-DocLayout); công thức toán (cần backend công thức). Chunk vẫn ngắn vì harness tạo một chunk cho mỗi block — gộp đoạn kề nhau là việc của chunker, ngoài IDP.

## Paddle trên GPU: đo thật và sửa (RTX 3050 6 GB, image `lumi-rag-paddle:gpu`)

Image GPU: stage `paddle-gpu` trong `Dockerfile.phase4-models` (`paddlepaddle-gpu` 3.3.1, CUDA 12.6), 7,9 GB; chạy với `--gpus`. Model đã cache sẵn (`PP-FormulaNet_plus-S`, `PP-DocLayoutV3`).

Đo trên trang 87 SGK (5 ảnh cắt công thức chép tay + cả trang):

| | GPU | CPU |
|---|---|---|
| Công thức / ảnh cắt | 0,26 s | 3,56 s |
| Layout / trang | 0,30 s | 10,0 s |
| VRAM đỉnh (công thức; công thức + layout trong 1 tiến trình) | 245 MB; 568 MB | — |

Chạy thật qua `FormulaRegions` (layout CPU + công thức GPU): 20,2 s/trang (lượt ấm; chủ yếu layout CPU). Layout + công thức cùng GPU (`formula_layout_device="gpu:0"`, `--formula-layout-device gpu:0`): **1,7 s/trang**, VRAM đỉnh 1.182 MiB (hai container, hai ngữ cảnh CUDA).

Sửa:
1. `PaddleSessionTransport` và `paddle_session_worker` từ chối **mọi trang bị giới hạn `max_pixels`**: ảnh render luôn lớn hơn giới hạn chút do làm tròn lên (1687×2371 = 4.000.177 > 4.000.000). Nay cho phép biên 1% ở cả hai phía.
2. Hai phiên GPU thường trú của cùng một job tự khoá nhau (treo đến deadline) vì khoá `gpu-0.lock` theo từng GPU. Nay job giành khoá một lần và chia sẻ (`shared_lease`); job khác vẫn bị loại bởi chính khoá đó.
3. Thêm `formula_layout_device` (mặc định `cpu`, giữ hành vi cũ).

Độ chính xác công thức (5 ảnh chép tay): công thức đơn giản đúng (`\sqrt{5,2}\approx2,28`, `\frac{43+45+46+41+40}{5}`); phân số xếp chồng dài sai (mất `s^2=`, mẫu số rác `\cdots{}^n`) và ŝ² rơi vào vòng lặp lặp token. Layout chỉ nhận ~2 trong ≥5 vùng công thức của trang. Công thức OCR vẫn `structure_unverified`, không vào RAG.
