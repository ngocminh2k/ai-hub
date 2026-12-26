# Dán link Hugging Face là chạy

## Why

Hub không có cách nào để có thêm model ngoài việc người vận hành cài tay trên từng máy, bằng những file không nằm trong repo. Người tải repo về vì thế không có gì để chạy.

## What Changes

- Dán link hoặc tên model Hugging Face trên trang quản lý hoặc qua API. Hub nói model chạy được không, chạy bằng gì, cần bao nhiêu VRAM và ổ đĩa, giấy phép gì, trước khi tải.
- Hub tự chọn máy đủ điều kiện, hoặc người dùng chỉ định. Model được **khoá** vào máy đó. Cài, chuyển và gỡ làm được từ máy nào cũng được.
- Máy được chọn tự tải (có tiến độ, tải tiếp khi mất mạng), tự chạy thử, đo VRAM, rồi mới báo sẵn sàng.
- Chuyển máy, thử lại và xoá model từ trang.
- Model GGUF trong LAN gọi được qua `/v1/chat/completions` và `/v1/embeddings`, có trả từng phần.
- Năm model nhạc thành "công thức" nằm trong repo, cài bằng một nút. Phần này không chặn phát hành 1.
- Chạy GGUF trên card NVIDIA (Windows), Mac chip Apple, và bằng CPU khi không có GPU.
- Một hàng chung cho mỗi model: chia lượt giữa các chương trình, thấy vị trí và thời gian chờ, huỷ được, có hạn chờ; máy chết thì việc được làm lại.
- Bỏ các khoảng chờ do hub tự tạo: nhận việc ngay, danh sách model và kết quả job trả lời nhanh.

Không làm trong đợt này: Whisper, tạo ảnh bằng diffusers, một model chia trên nhiều máy, tự chuyển model khi máy tắt, chạy code lạ từ Hugging Face, card AMD và Intel, nhiều GPU trên một máy, nhiều yêu cầu song song trên một model, cách ly tiến trình chạy model.

## Capabilities

### New Capabilities

- `model-install`: đọc link, báo khả năng chạy, tải, thử, gỡ.
- `model-placement`: thông tin máy, chọn máy, khoá model vào máy.
- `hub-llm`: gọi model ngôn ngữ trong LAN qua API kiểu OpenAI.
- `hub-queue`: hàng chung và chia lượt giữa các chương trình.
- `hub-speed`: mức trễ tối đa hub được thêm vào.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Mới: `hub/hf.py`, `hub/fetch.py`, `hub/placement.py`, `hub/models.py`, `hub/runner.py`, `hub/line.py`, `recipes/`, `gateway/ui/models.js`.
- Sửa: `hub/worker.py`, `hub/cli.py`, `adapters/d3.py`, `hub/registry.py`, `gateway/router.py`, `gateway/ui/`, `docs/API.md`, `docs/openapi.json`.
- Không thêm thư viện nào: `huggingface_hub` không tải tiếp được sau khi khởi động lại, nên phần tải tự viết bằng thư viện chuẩn.
- Cần `add-desktop-app` task 1.1 (tải công cụ), 2.2 (dạng lỗi và `/v1/hub`) và 2.3 (thông tin máy).
- Worker bản cũ vẫn phục vụ model của nó, nhưng không được chọn để cài model mới.
