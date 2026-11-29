# Phase 4 — DeepDoc Unified Engine

**Trạng thái: PARTIAL — đã triển khai local; chưa đạt toàn bộ acceptance gates để gọi COMPLETE.**

Ngày: 2026-11-17. Owner: RAG / IDP. Các nhãn PR 4.1–4.4 dưới đây là nhóm thay đổi local, chưa tạo commit/PR trên GitHub. Default production vẫn `legacy` và Canonical v1; không migration database, không re-index dữ liệu người dùng, không chuyển sang Phase 5.

## Kết quả và bằng chứng

| Kiểm tra | Kết quả |
|---|---|
| Docker core, toàn bộ Phase 0–4 | **267 passed, 2 strict xfailed**, 40.03 giây |
| Windows Python 3.12, toàn bộ | **247 passed, 17 skipped, 2 strict xfailed**, 28.09 giây |
| Lint các file thay đổi/new Python | PASS |
| Marker thật, qua acquisition → merge → finalize → Canonical v2 | PASS |
| Paddle PP-DocLayoutV3 thật | PASS |
| Paddle PP-FormulaNet_plus-S thật | PASS; nhận đúng 1 fixture `x+y=z` |
| PaddleOCR-VL thật | **FAILED/BLOCKED: OOMKilled**, exit 137, giới hạn 5 GiB/2 CPU |
| Chunker hiện có → SQLite → BM25 → citation | PASS; không dùng mock retrieval |

Hai XFAIL giữ nguyên: `IDP-B2` của đường legacy point/pixel bbox và `PARSER-W1` của original Parser đọc spanning table. Không đổi strict XFAIL thành skip/pass, không sửa original Parser hay historical golden. Các skip Windows chủ yếu là real Tesseract/CLI chỉ có trong Docker; Docker core không có skip.

Bằng chứng lưu cùng báo cáo:

- [Hồi quy Docker](evidence/core-regression.log), [Windows](evidence/windows-regression.log), [lint](evidence/lint.log).
- [Model execution + package/image/weight fingerprints](model-execution.json), [log](evidence/model-execution.log).
- [Smoke test image digest bất biến](evidence/image-digest-smoke.json), [log](evidence/image-digest-smoke.log).
- [OCR-VL memory failure](evidence/paddle-vl-failure.log), [structured failure](paddle-vl-failure.json).
- [Marker raw table output ban đầu](evidence/marker-initial-structured-output.json), [input độc lập](evidence/marker-initial-input.png).
- [Raw Marker](evidence/marker-raw.json), [Paddle Layout](evidence/paddle-layout-raw.json), [Paddle Formula](evidence/paddle-formula-raw.json) của lượt delivery.
- [Benchmark đo thật](evaluation.json), [log](evidence/evaluation.log).
- [Danh mục file thay đổi](changes.json), [patch so với snapshot Phase 3](phase4.patch), [hash trước thay đổi](before-source.json).
- [Tổng hợp kiểm chứng và artifact hashes](verification.json).
- [Hợp đồng Canonical/PublishPolicy/RAG](CONTRACT.md).

Artifact PDF/PNG/L1/raw JSON đầy đủ của lượt model nằm tại `demo-ui/local-live/phase4-delivery-models/`; runtime failures ở `phase4-vl-final-limit/`. Model weights nằm trong Docker named volumes, không nằm trong repo. Log đầu tiên của VL có `unexpected EOF` khi Docker engine lỗi; sau phục hồi, lượt có giới hạn xác nhận `State.OOMKilled=true`, không nhận output và đã force-remove container.

## PR 4.1 — Advanced backends

Triển khai `idp/ocr/backends/advanced.py`, `model_worker.py`, `Dockerfile.phase4-models`; mở rộng registry/routing/service. Core image không cài package model nặng. Marker và Paddle có image riêng, Python 3.12, timeout/CPU/RAM/output-size limits, request/cache mounts và cleanup theo container name.

Marker chạy local `marker-pdf 2.2.0`, `surya-ocr 0.23.0`, `indra-ocr 1.1.2`, `torch 2.10.0+cpu`, chế độ fast không hosted LLM. Paddle chạy `paddleocr 3.7.0`, `paddlex 3.7.2`, `paddlepaddle 3.3.1`. Phiên bản và image digest cụ thể nằm trong JSON execution, không lấy version string làm bằng chứng model đã chạy.

Các backend đều đưa output vào `StructuredAcquisitionResult`, cùng `BackendAcquirer`, `ResourceLedger`, `ImageFrame`, `EvidenceMerger` và finalization hiện có. Giữ block type/order, geometry, HTML/LaTeX/raw model payload và producer provenance. Layout score không biến thành recognition confidence. Không có confidence recognition thì L2 giữ `None`, nội dung model không được index theo default policy.

`acquisition_verifier()` đã chạy với output model thật qua `IdpVerificationRuntime`, append candidate/evidence rồi qua merger/finalization. Source/raw candidate và prefix cũ được giữ nguyên. Đây là admission của reread, **không phải lexical proof hay chứng nhận model đồng thuận**.

Selection hỗ trợ capability/cost/availability, math signal, per-page override, crop theo vùng, native tốt zero OCR và explicit failure. `auto` bỏ qua factory không khả dụng theo cost order; tên backend chỉ định rõ không có hidden fallback. Vùng crop hiện dùng backend đã chọn cho trang, chưa có bộ chọn model riêng cho từng table/formula region hay bộ tối ưu chất lượng đa model tự động.

Test thêm: registry capability/cost, unavailable image/factory, mixed-page override, native zero factory, timeout cleanup, real OCR v2, source/frame contracts và reread append-only. Compatibility: legacy/v1 và Tesseract vẫn qua toàn bộ hồi quy. Rollback: giữ config mặc định.

**Giới hạn:** VL adapter có nhưng chưa được tuyên bố hỗ trợ vận hành thành công trên máy này. Thử bounded resolution/generation vẫn bị OOM tại 5 GiB; VM Docker có khoảng 7.62 GiB tổng RAM. Không thay config RAM toàn máy hoặc cài GPU runtime mới để che blocker.

## PR 4.2 — Structured understanding

`idp/pdf/understanding.py` giữ native structures và OCR proposals qua L1/finalization:

- Table: region, rows/columns/cells/source spans/bbox native; HTML merged cells/header tags từ model; native topology độc lập. Khi OCR topology khác vùng native chồng lấp, giữ alternative và `MODEL_NATIVE_TOPOLOGY_DISAGREEMENT`. Không bịa cell bbox khi model chỉ có HTML. Header native không đủ evidence vẫn unknown.
- Formula: original text/LaTeX/raw region/frame/producer và syntax validation. Kiểm tra fraction/root/superscript/subscript/integral/summation/matrix; syntax hợp lệ không chứng minh nhận dạng đúng. Formula OCR luôn chưa được xác minh.
- Figure: giữ figure inventory, số/caption/source references và region graph hiện có. Test ba hình trong một trang, hai caption đúng và một hình thiếu caption. Model description tách khỏi source caption, không thành OCR text.
- Question: tái sử dụng grouping hiện có, giữ stem/options/shared instructions/source segments, geometry references tới structures và các section lời giải có cue rõ. Chunker gom question/context cùng unit; không đoán đáp án hay tự join mã đề.
- Native multi-column layout và cross-page reconciliation hiện có được giữ nguyên cùng evidence; không tự nối model tables qua trang khi thiếu bằng chứng.

Test thêm: native table cell geometry, merged-cell proposal, native/model topology conflict, invalid LaTeX, formula syntax families, captions, source/model separation và question/context qua chunker. Structured model payload được serialization round-trip và giữ qua finalization.

**Giới hạn:** preservation/validation không đồng nghĩa mọi bảng/công thức đã hiểu đúng. Marker có real raw table outputs ở lượt fixture ban đầu (`phase4-model-request/marker.json`), nhưng fixture 2×2 của lượt delivery được model nhận thành text blocks. Không tuyên bố bảng OCR đạt cell F1=1; chỉ benchmark bảng **native** bên dưới đo được mức đó. Không có benchmark nhận dạng đầy đủ matrices/systems/complex formula hay table TEDS. Association còn phụ thuộc source geometry/cues, không có proof engine mới cho nội dung hình.

## PR 4.3 — Canonical v2 / PublishPolicy

`idp/publish.py` triển khai projector từ L1 thật, schema allowlist/validation, đủ candidates/provenance, ba trường role/verification/eligibility, policy version/fingerprint, routing inputs và `iter_retrievable_blocks()`.

Tests tấn công cả khi tính lại integrity hash: đổi schema, eligible/role/status/confidence/source/evidence/text, xóa candidate, đổi page state, geometry/structured payload hoặc thêm Markdown ngoài hợp đồng đều bị từ chối. Quality reasons được tính lại; không chỉ tin cờ ghi trong JSON.

Tests chặn confidence .59/.79, unresolved OCR alternative, duplicate, model description; SQLite và output `to_v1()` không chứa text bị chặn. `from_v1()` bảo thủ: legacy unknown/excluded, không fake L1/proof/location. Shadow v2 giữ Canonical v1 authoritative và output unified trong thư mục riêng.

Compatibility/rollback: Canonical v1 vẫn mặc định. L1/evidence contract 11 không đổi field; serde thêm allowlist subclass acquisition. Không sửa dữ liệu L1 để hợp định dạng L2. Xem [CONTRACT.md](CONTRACT.md) về trust boundary: integrity hash không thay chữ ký hoặc user authorization.

## PR 4.4 — RAG thật và benchmark

`retrieval/canonical_harness.py` tái sử dụng chunker/validator và FieldedBM25 của repo, thêm SQLite persistence nhỏ phục vụ integration/evaluation. Không dựng production RAG Service mới, không merge AI Tutor.

Index chỉ nhận `iter_retrievable_blocks()`, không lưu toàn bộ canonical/L1/alternatives. Index lại cùng source/version là idempotent. Chunk giữ version/page/region/candidate/evidence/offsets. Citation resolver kiểm tra lại nguồn eligible, offsets, text toàn chunk và document version; appended hallucination bị từ chối.

Publication và quyền người dùng tách biệt: callback current-access bắt buộc trả đúng `True`, fail closed khi exception/unavailable; filter theo scope không cấp quyền. Authorization chạy trước khi nạp nội dung vào BM25. Đây là callback tích hợp, chưa nối quyền production của Core.

Đánh giá bằng `tests/evaluate_phase4.py`: **8 PDF, 10 câu hỏi**, ground truth là câu/text/cell/page do draw commands độc lập tạo. Gồm native, scan Tesseract, mixed, bảng, công thức ASCII, nhiều cột, tiếng Việt và hình có caption. Không dùng OCR làm ground truth.

| Metric đo được | Kết quả |
|---|---|
| CER / WER, mỗi fixture | 0 / 0 |
| Source units tìm thấy đúng thứ tự | 8/8 documents |
| Native table cell precision/recall/F1 | 1 / 1 / 1, 6 cells |
| Figure-caption đúng | 1/1 association |
| Native ASCII formula text exact | true |
| Paddle formula exact match, fixture riêng | 1/1 mẫu `x+y=z` |
| Publication token precision/recall | 1 / 1 |
| Missing/unsupported-or-repeated source tokens | 0 / 0 |
| Source units thiếu token / exact-unit duplicate rate | 0 / 0 |
| Recall@1 / Recall@5 / MRR | 1 / 1 / 1 |
| Citation correctness / source attribution coverage | 1 / 1 |
| Hits khi current access bị từ chối | 0 |

Các metric publication=1 thuộc bộ native/Tesseract synthetic này. Chúng **không bao gồm** coverage của model transcription bị policy giữ lại; lượt advanced models có 0 published blocks vì thiếu recognition confidence/proof. False exclusion trên model cần bộ đánh giá riêng. Retrieval relevance hiện đo đúng source/page, chưa chấm chất lượng đáp án sinh ra. Bộ 10 câu rất nhỏ/dễ, **không tuyên bố QAS-06** hay chất lượng giáo trình thực tế. TEDS, peak RAM, complex-formula accuracy và corpus có bản quyền sử dụng: NOT MEASURED/NOT AVAILABLE.

## Tái chạy

Từ `services/rag`, core không cần GPU/model weights:

```powershell
docker build -f Dockerfile.phase0 -t lumi-rag-phase4:local .
docker run --rm --memory 2g --cpus 2 lumi-rag-phase4:local python -m pytest tests -q
docker run --rm lumi-rag-phase4:local python tests/evaluate_phase4.py --out /tmp/phase4-evaluation
```

Lệnh benchmark trên in kết quả và ghi JSON trong container; mount output directory nếu muốn giữ file. Artifact báo cáo hiện tại đã giữ ở `evaluation.json`.

Model images riêng:

```powershell
docker build -f Dockerfile.phase4-models --target marker -t lumi-rag-marker:phase4 .
docker build -f Dockerfile.phase4-models --target paddle -t lumi-rag-paddle:phase4 .
```

Với bản nguồn hiện tại, chạy `tests/execute_phase4_models.py --out <local-output> --backends marker --timeout 240` bằng Python có requirements core, `PYTHONPATH` trỏ tới `services/rag`, Poppler trên PATH và Docker CLI. Windows local dùng `.venv/Scripts/python.exe`, Poppler đã nằm dưới `.venv/poppler/.../Library/bin`; helper `tests/conftest.py` thiết lập PATH cho pytest. Script không được pytest tự collect, không dùng mock transport. Chạy `--backends paddle-vl` riêng để kiểm chứng blocker; không coi backend này là PASS.

## Còn lại / bàn giao tiếp theo

1. Chạy OCR-VL trên môi trường đủ RAM hoặc GPU và đo peak memory; chưa có evidence thành công cho backend này.
2. Kiểm chứng/cải thiện OCR table/formula trên corpus học thuật có quyền sử dụng; đo TEDS/cell F1/formula accuracy/reading order/caption association ở quy mô có ý nghĩa. Các dạng complex math hiện mới kiểm tra preservation/syntax, chưa có chứng cứ recognition tổng quát.
3. Hoàn thiện per-region backend choice và verification/agreement workflow có bằng chứng; không nới PublishPolicy để đưa unknown-confidence/model-only content vào index.
4. Nối current-access callback và index adapter production theo hợp đồng service sở hữu, sau khi có đặc tả; harness không tự tạo endpoint/permission rule.
5. Mở rộng evaluation tối thiểu 100 câu trước khi đánh giá QAS-06. Chưa bắt đầu Phase 5.

Đây là các phần chưa đạt để giữ nhãn **PARTIAL**, không phải lý do bỏ qua những thay đổi đã có kiểm chứng. Các thay đổi frontend/Core có sẵn trong workspace không thuộc patch Phase 4.
