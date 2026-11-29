# Paddle GPU và công thức theo vùng — 2026-11-18

Backend GPU hiện hành và cách chạy nằm trong [DeepDoc scan GPU](SCAN_GPU.md).

> Báo cáo lịch sử. Nhánh FormulaNet theo crop, benchmark riêng và Dockerfile session đã được gỡ khỏi PDF Unified. Các lệnh dưới đây áp dụng cho bản nguồn tại thời điểm đo.

Đã sửa đường chạy GPU local và kiểm chứng trên RTX3050 Laptop6GiB, driver572.70. Giữ nguyên mặc định CPU/legacy; không bật cutover, không commit/push, không index sách vào RAG.

## Thay đổi

- Image riêng `lumi-rag-paddle:gpu`: `paddlepaddle-gpu==3.3.1`, CUDA12.6, PaddleOCR3.7.0/PaddleX3.7.2. Không thay image CPU. Wheel CUDA/framework tải một lần lớn hơn model công thức. Lệnh cu126 theo [tài liệu chính thức Paddle](https://paddlepaddle.github.io/FastDeploy/get_started/installation/nvidia_gpu/).
- Transport truyền `--gpus device=N`, chọn device thực trong container; GPU vật lý N được ánh xạ thành `gpu:0` trong container. Cache identity phân biệt device, worker, package/weight và cấu hình. Backend GPU tính vào ResourceLedger GPU; mặc định `max_gpu_calls=0`, yêu cầu opt-in ngân sách dương.
- Session Paddle layout/formula giữ model qua nhiều ảnh của cùng job, đóng khi job kết thúc/lỗi/deadline. CPU cũng dùng session; không nạp lại model mỗi crop. Không có hàng đợi thứ hai: dùng runtime queue/lease hiện tại.
- `formula_regions=True`: text vẫn được đọc bằng Tesseract/legacy-hybrid, chạy song song như trước; sau đó layout CPU tìm vùng công thức. Chỉ crop được gửi FormulaNet, tối đa8 vùng/trang,262144 pixel/crop mặc định. Vùng lớn hơn35% trang bị bỏ qua; tọa độ ngoài trang/NaN/nhãn không phải công thức bị loại. Crop/resize là transform có SHA và affine mapping, giữ nguồn/trang/bbox đúng.
- Không dùng Marker/VL đọc toàn trang chỉ vì có công thức. Với supplement, `auto` dùng lane text legacy-hybrid. Không bật PaddleOCR-VL GPU trên profile này: chưa có bằng chứng phù hợp VRAM6GiB.
- GPU OOM được nhận diện riêng. Nếu còn ngân sách, đóng session GPU, giải phóng lease, thử CPU một lần; phần còn lại của job dùng session CPU. Lỗi khác không bị đổi thành OOM. Lỗi công thức giữ text acquisition cũ và ghi review trong `ocr_attempts.json`.
- Hai loại admission: lease bộ nhớ cho job layout+formula, và lease theo GPU vật lý trong suốt thời gian model cư trú. **Không thả lease giữa hai batch khi model vẫn chiếm VRAM**: làm vậy không giải phóng VRAM và có thể cho job khác nạp thêm model gây OOM. Điều phối thận trọng một job supplement nặng tại một thời điểm; text CPU của các job khác không bị khóa bởi lease này.
- Các worker trên cùng GPU phải dùng chung `DEEPDOC_GPU_LOCK_DIR`. Không coi filesystem lock là scheduler đa máy/đa namespace. Process khác ngoài runtime vẫn có thể chiếm VRAM; OOM fallback vẫn cần thiết.

## Kiểm chứng thực tế

Source: sách Toán10 người dùng cung cấp, **trang vật lý87**. Layout tìm2 vùng; hai crop CPU/GPU có byte và SHA giống nhau. Công thức dùng `PP-FormulaNet_plus-S`; layout dùng `PP-DocLayoutV3`. Một lượt mỗi cấu hình, không phải P95 hay benchmark toàn bộ sách.

| Phép đo | CPU | GPU |
| --- | ---: | ---: |
| Layout trang87, gồm khởi tạo session | 28.063s | 15.828s trong lượt layout GPU riêng |
| Công thức crop0,5452px, gồm khởi tạo | 18.140s | 18.625s |
| Công thức crop1,17105px, model đã nạp | 23.203s | 0.718s |
| Model công thức nạp trong job2crop | 1 | 1 |

Layout GPU chạy thêm trang86 và88: mỗi trang0.312s, cả ba trang chỉ nạp model một lần. Đây là ba trang lân cận, **không** phải bộ đáp án chép tay ba trang đã được nghiệm thu.

Sampler Docker/nvidia-smi ghi nhận: formula GPU439MiB VRAM toàn máy; layout GPU743MiB. RAM container formula GPU khoảng1.876GiB, layout GPU1.610GiB; CPU formula khoảng930MiB, layout khoảng872MiB. Đây là **đỉnh quan sát qua lấy mẫu**, có thể bỏ lỡ peak ngắn, không phải giới hạn bảo đảm. VRAM là số toàn GPU, không suy ra từ RAM. Container có cap4GiB riêng.

CUDA smoke thực: compiled-with-CUDA=true,1 GPU, active device=`gpu:0`, tổng tensor64×64 toàn số1 bằng4096. Inference formula trả metadata `cuda_compiled=true`, `active_device=gpu:0`; sampler quan sát GPU hoạt động. Không dùng tên backend làm bằng chứng duy nhất.

## Giới hạn chất lượng — chưa được coi là sửa hết OCR

GPU tăng tốc, không sửa độ chính xác model. Cả CPU và GPU cho cùng output trong hai crop: chỉ số Q3 có LaTeX chưa sạch, công thức phương sai bị sinh chuỗi LaTeX lỗi. Đáp án đối chiếu được đọc từ ảnh gốc, không lấy output model làm ground truth. Vì vậy không công bố accuracy phần trăm từ mẫu này.

Model proposals vẫn confidence chưa xác minh và không tự publish vào RAG. Test tích hợp đối chiếu toàn bộ observation Tesseract trước/sau supplement, giữ eligibility cũ và chặn công thức giả; khi supplement lỗi, text vẫn được giữ. Fixture scan nhỏ ở DPI144 không tạo text trong lượt kiểm tra riêng; test bảo toàn dùng DPI216 mặc định và thực sự có text. Không nới publication gate để làm test xanh.

Thử thêm render4M pixel vẫn không sửa được LaTeX phương sai: crop19431/59976px, lần lượt20.547s lạnh/1.625s nóng. Không âm thầm thêm preprocessing hay tuyên bố model S đủ chính xác từ hai ảnh. Batch GPU hiện là một crop/lần để chặn peak.

Layout chạy được GPU không đồng nghĩa đã sửa mọi lỗi thứ tự đọc2cột. Supplement dùng layout để tìm công thức, không thay toàn bộ thuật toán đọc text. Chưa chạy OCR-VL GPU, stress sách106trang, benchmark handwritten/công thức phức tạp lớn, hay chứng nhận chất lượng SGK. Real-book benchmark này kiểm chứng model/crop/session; test full service dùng Tesseract thật + transport công thức ghi sẵn để kiểm tra hợp đồng và failure path, không giả nhận GPU inference end-to-end.

## Chạy local

Build từ repo root:

```powershell
docker build -f services/rag/Dockerfile.paddle-gpu -t lumi-rag-paddle:gpu services/rag
```

Trên host có Tesseract/Poppler và Docker GPU, chạy từ `services/rag`:

```powershell
python -m idp.pdf.service 'path/to/sample.pdf' `
  --engine unified --canonical-version 2 --language vie --pages 86-88 `
  --ocr-backend tesseract --formula-regions --paddle-device gpu:0 `
  --max-gpu-calls 24 --max-calls 80 --timeout-seconds 900 --out ./results-gpu
```

Máy Windows hiện chưa có executable Tesseract trên PATH; Tesseract thật đã kiểm chứng trong core Docker. Không mount Docker socket vào model container để lách việc này. Benchmark model độc lập không cần cài Tesseract host:

```powershell
$env:PYTHONPATH = (Get-Location).Path
python tools/benchmark_paddle_regions.py --pdf 'path/to/sample.pdf' --pages 87 --device gpu:0 --out ./results-formula-gpu
python tools/benchmark_paddle_regions.py --pdf 'path/to/sample.pdf' --pages 87 86 88 --device gpu:0 --layout-only --out ./results-layout-gpu
```

Runtime job dùng `resource_limits`: `ocr_backend="tesseract"`, `formula_regions=true`, `paddle_device="gpu:0"`, `max_gpu_calls`, `formula_max_pixels`, `formula_max_regions`, deadline/call/pixel budgets. Giới hạn admission tài liệu và ResourceLedger vẫn độc lập; full-book cần cấu hình cả hai theo RAM thực, không chỉ tăng timeout. Supplement hiện tái sử dụng model trong job; chưa có checkpoint StageCache riêng cho bước layout/crop supplement giữa các job. Cache/resume của acquisition text và backend Paddle trực tiếp vẫn dùng StageCache hiện hữu.

## Bằng chứng

Log/metrics bên dưới ghi execution thực; các lỗi môi trường khi thử nghiệm không được đổi thành PASS. Checksum source/image và kết quả cuối nằm trong `verification.json`. Các mẫu sách đầy đủ không được chép vào docs hoặc index.

- Full regression: **348 PASS,1 SKIP DOCX binding,2 strict XFAIL cũ**,79.59s, core container2CPU/2GiB, source snapshot trong filesystem container. Đã bổ sung `COPY tools` vào Dockerfile.phase5 vì native_spike đã chuyển khỏi package.
- Test GPU/crop/retention: **7 PASS**,10.92s. OOM→CPU là fault injection có tính ngân sách, không phải cố tình làm card OOM thật. Tesseract trong test retention chạy thật; model response ghi sẵn chỉ dùng kiểm tra hợp đồng, không tính accuracy GPU.
- Lint các file thay đổi: PASS.
- [CUDA smoke](evidence/paddle-gpu-smoke.log), [full regression](evidence/paddle-gpu-verified-tests.log), [test contract](evidence/paddle-gpu-target.log).
- [CPU trang87](evidence/paddle-book-cpu-measurements.json), [GPU trang87](evidence/paddle-book-gpu-measurements.json), [GPU layout3trang](evidence/paddle-layout-gpu-measurements.json), [GPU crop độ phân giải cao](evidence/paddle-book-gpu-hires-measurements.json). Resource samples đi kèm từng lượt.

Chưa bật mặc định GPU hay production. Không có đánh giá accuracy trên toàn bộ106trang; không coi việc inference chạy thành công là xác minh nội dung.
