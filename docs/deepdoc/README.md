# DeepDoc và RAG tài liệu

Mã nguồn nằm trong [services/rag](../../services/rag/README.md). Pipeline nhận tài liệu, chạy **Unified Adaptive Hybrid IDP** (`Native-first, CPU-first, GPU-on-demand`), tạo Canonical v1 (`idp-canonical-1` kèm contract/provenance tại `idp/canonical/` và cổng xuất bản fail-closed `idp/publish.py`), chiếu sang Markdown giữ nguyên công thức/bảng (`indexing/canonical_text.py`), chia đoạn bằng **`idp-text-chunking-10`** và lập chỉ mục. Retrieval kiểm tra quyền hiện hành hai lần (trước khi tạo tập ứng viên và trước khi trả về), chuẩn hóa chính tả tiếng Việt Layer A cho BM25, đóng gói ngữ cảnh theo ngân sách token với cận token chính xác và sinh trích dẫn kiểm chứng được theo span nguồn.

| Thành phần | Vai trò |
| --- | --- |
| `idp/`, `contracts/canonical.py` | Adaptive Hybrid IDP (`L0` native → `L1` Tesseract → `L2` PP-DocLayoutV3 → `L3` selective PaddleOCR-VL 1.6 → `L4` cross-read & fail-closed publish gate) |
| `chunking/`, `indexing/`, `embedding/` | Chia đoạn `idp-text-chunking-10`, chiếu Canonical sang Markdown (`canonical_text.py`), tạo bundle có phiên bản và đọc embedding ONNX local |
| `search/`, `retrieval/`, `packing/` | BM25 có trường bigram + chuẩn hóa chính tả tiếng Việt Layer A (và Layer B opt-in), hybrid fusion, rerank, lọc quyền và lắp ngữ cảnh lân cận tối ưu token |
| `citations/`, `generation/` | Trích dẫn theo span nguồn (bảo toàn dấu `;` trong tọa độ `(x; y)`), adapter `llama.cpp` và `OpenAICompatibleGenerator` (keep-alive pooling, multiline quote snapping) |

## Tài liệu chi tiết

- [So sánh và phân tích hiệu năng giữa 2 lần cập nhật RAG](rag-update-comparison.md)
- [Tổng quan thư viện & Adaptive Hybrid IDP](../../services/rag/README.md)
- [Chi tiết tầng Chunking (`idp-text-chunking-10`)](../../services/rag/chunking/README.md)
- [Chi tiết tầng Generation & Grounding](../../services/rag/generation/README.md)

## Chạy kiểm thử

Dùng Python 3.12 và chạy từ `services/rag` trên Windows. Các test trích xuất PDF thật cần Poppler trên `PATH`; test OCR cần Tesseract và `traineddata` tiếng Việt/Anh.

```powershell
py -3.12 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-phase0.lock.txt -r requirements-rag-models.lock.txt
.venv/Scripts/python.exe -m pytest -q -ra -p no:cacheprovider
```

## Trạng thái cập nhật hiện tại (2026-12-23)

- **Tích hợp trên `main` & Production:** Toàn bộ thư viện `services/rag` đã hợp nhất vào `main` và đang chạy live trong `lumi-mvp-ai` & `lumi-mvp-ai-worker` trên Cloud Run (`asia-southeast1`).
- **Pipeline Office → PDF → Vision OCR:** Tài liệu `.docx`/`.pptx` được `lumi-mvp-document` chuyển sang PDF bằng LibreOffice (dùng chung cho cả xem trước giữ nguyên định dạng lẫn đầu vào AI). Với `AI_OCR_VISUAL_PAGES=true`, trang đề được đọc trực tiếp bằng **`google/gemini-3.8-flash`** (Google Vertex qua OpenRouter, độ phân giải `1600px`), bảo toàn thứ tự đọc từ trên xuống dưới, công thức MathType và mô tả hình học có gắn nhãn (`[Hình 1: ...]`, `[Hình A: ...]`).
- **Retrieval & Grounding:** Hỗ trợ khóa tài liệu đích khi lớp có nhiều tài liệu (`_narrow_active_by_named_document` đối chiếu tiêu đề chính trước dấu `—` và tiêu đề/tên trường ở trang 1), cưỡng chế `guidance_only` cho câu hỏi phụ trong phiên `STEP_BY_STEP` để không lộ đáp án sớm, và gắn tên tài liệu thật vào trích dẫn.
- **Chunking & Benchmark lịch sử:** Dùng **`idp-text-chunking-10`**. Kết quả đo benchmark lịch sử trên `rag-100` (BGE-M3 ONNX CPU, `295 passed, 0 failed`) xem tại [rag-update-comparison.md](rag-update-comparison.md).
