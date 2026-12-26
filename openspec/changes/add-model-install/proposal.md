# Dán link Hugging Face là chạy

## Why

Hub không có cách nào để có thêm model ngoài việc người vận hành cài tay trên từng máy, bằng những file không nằm trong repo. Người tải repo về vì thế không có gì để chạy.

## What Changes

- Dán link hoặc tên model Hugging Face trên trang quản lý hoặc qua API. Hub nói model chạy được không, chạy bằng gì, cần bao nhiêu VRAM và ổ đĩa, giấy phép gì, trước khi tải.
- Hub tự chọn máy đủ điều kiện, hoặc người dùng chỉ định. Model được **khoá** vào máy đó.
- Máy được chọn tự tải (có tiến độ, tải tiếp khi mất mạng), tự chạy thử, đo VRAM, rồi mới báo sẵn sàng.
- Chuyển máy, thử lại và xoá model từ trang.
- Model GGUF trong LAN gọi được qua `/v1/chat/completions` và `/v1/embeddings`, có trả từng phần.
- Năm model nhạc thành "công thức" nằm trong repo, cài bằng một nút.
- Chạy GGUF trên cả card NVIDIA (Windows) và Mac chip Apple.
- Bỏ các khoảng chờ do hub tự tạo: nhận việc ngay, danh sách model và kết quả job trả lời nhanh.

Không làm trong đợt này: Whisper, tạo ảnh bằng diffusers, một model chia trên nhiều máy, tự chuyển model khi máy tắt, chạy code lạ từ Hugging Face, card AMD và Intel.

## Capabilities

### New Capabilities

- `model-install`: đọc link, báo khả năng chạy, tải, thử, gỡ.
- `model-placement`: thông tin máy, chọn máy, khoá model vào máy.
- `hub-llm`: gọi model ngôn ngữ trong LAN qua API kiểu OpenAI.
- `hub-speed`: mức trễ tối đa hub được thêm vào.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Mới: `hub/hf.py`, `hub/placement.py`, `hub/models.py`, `hub/runner.py`, `recipes/`, `gateway/ui/models.js`.
- Sửa: `hub/worker.py`, `hub/registry.py`, `gateway/router.py`, `gateway/ui/`, `docs/API.md`, `docs/openapi.json`.
- Thư viện mới: `huggingface_hub`.
- Cần `add-desktop-app` task 1.1 (tải công cụ), 2.2 (key quản trị) và 2.3 (thông tin máy).
- Worker bản cũ vẫn phục vụ model của nó, nhưng không được chọn để cài model mới.
