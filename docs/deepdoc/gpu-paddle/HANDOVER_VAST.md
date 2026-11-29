# Bàn giao OCR Lumi trên Vast.ai

Ngày 24/11/2026 · Service Document

## Đã triển khai

- `document-worker` gọi PaddleOCR‑VL 1.6 GGUF qua `ocr-tunnel` bằng Direct SSH. Trên Vast, Supervisor quản lý tiến trình `lumi-ocr` chạy llama.cpp `b12602` trên RTX 5070 12 GB. API OCR chỉ lắng nghe ở `127.0.0.1:8111`.
- Đã chuyển worker sang tunnel và dừng container `vl-ocr` local. OCR chạy trực tiếp trên instance Vast. `PP-DocLayoutV3` đang tắt.
- Lúc chuyển, worker kết nối được PostgreSQL và xử lý PDF scan thử một trang qua đúng hàm xử lý tài liệu. Cả 3 khối văn bản mang nguồn `paddleocr_vl_gguf`. Kết quả `NEEDS_REVIEW` đưa tài liệu vào bước duyệt. Sau khi dừng OCR local, tunnel vẫn báo `healthy` và API trả `{"status":"ok"}`.
- Lúc viết bàn giao, Docker Desktop Linux engine chưa truy cập được. Cả Direct SSH và Proxy SSH đều trả `Connection refused`, nên trạng thái chạy hiện tại chưa xác nhận lại được.

## Khôi phục và kiểm tra

1. Kiểm tra instance ở **Vast → Instances**. Nếu địa chỉ thay đổi, lấy lại **Direct SSH Connect** và cập nhật `OCR_SSH_HOST`, `OCR_SSH_PORT`, `OCR_SSH_USER` trong `.env`. Gắn public key của người vận hành vào instance và xác minh SSH host key trước khi cập nhật `known_hosts`.
2. `OCR_SSH_KEY_PATH` và `OCR_SSH_KNOWN_HOSTS_PATH` trỏ tới key và `known_hosts` cục bộ trong `.local/ocr-tunnel/`. Cấu hình đang dùng `OCR_TUNNEL_FORWARD_LAYOUT=0`, `IDP_LAYOUT_URL=`, `IDP_VL_OCR_PARALLEL=2` và `IDP_VL_OCR_REVISION=paddleocr-vl-1.6-gguf-f3ae46ec8850-204d757d7610`.
3. Trên Vast, kiểm tra bằng `supervisorctl status lumi-ocr` và `curl -fsS http://127.0.0.1:8111/health`. Model và log nằm ở `/root/.local/share/lumi-ocr/`. Khi dựng instance mới, dùng `.local/ocr-tunnel/bootstrap-vast.sh` trên máy đã triển khai để tải bản đã ghim, kiểm tra SHA-256 và cài cấu hình Supervisor. Thư mục `.local/` nằm ngoài Git. Bàn giao script qua kênh riêng và cấp key SSH riêng cho người tiếp quản.
4. Khi OCR trên Vast đã sẵn sàng, mở Docker Desktop và chạy từng lệnh từ repo root trong PowerShell. Đợi worker xử lý xong tài liệu đang chạy trước khi tạo lại container. Dừng nếu có lệnh báo lỗi.

```powershell
$remote = @('-f','compose.yaml','-f','compose.full.yaml','-f','compose.remote-ocr.yaml')
docker compose @remote up -d --wait --wait-timeout 120 --no-deps ocr-tunnel
docker compose @remote up -d --no-deps document-worker
docker compose @remote exec -T document-worker python -m idp.verify_remote --vlm-mode full
```

Bài kiểm tra dùng PDF giả lập. Kết quả mong đợi có `"pass": true` và `vl_sourced_blocks` lớn hơn 0. Nếu tunnel chưa khỏe, xem `docker compose @remote logs --tail 50 ocr-tunnel` và kiểm tra lại SSH cùng trạng thái Supervisor.

## Quay về GPU local

Máy local cần Docker có NVIDIA GPU và `VL_OCR_MODEL_DIR` trỏ tới thư mục chứa hai file GGUF, gồm model và projector. Dùng cùng `IDP_VL_OCR_REVISION` nếu weights trùng với bản trên Vast. Đợi worker xử lý xong việc đang chạy, sau đó chạy từng lệnh và dừng nếu có lỗi. Biến `$remote` lấy từ đoạn lệnh trên.

```powershell
$local = @('-f','compose.yaml','-f','compose.full.yaml','-f','compose.vl.yaml')
docker compose @local up -d --wait --wait-timeout 180 --no-deps vl-ocr
docker compose @local up -d --no-deps document-worker
docker compose @local exec -T document-worker python -m idp.verify_remote --vlm-mode full
docker compose @remote stop ocr-tunnel
```

[Cấu hình OCR qua SSH](../../../compose.remote-ocr.yaml) · [Cấu hình OCR local](../../../compose.vl.yaml) · [Bài kiểm tra PDF](../../../services/rag/idp/verify_remote.py)
