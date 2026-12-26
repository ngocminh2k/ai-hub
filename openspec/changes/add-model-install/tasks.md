# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test dùng máy tải Hugging Face giả và `llama-server` giả; không chạm hub thật, không tải trọng số thật.

Cần trước: `add-desktop-app` task 1.1. Mục 4 cần thêm task 2.2 và 2.3 của đợt đó.

## 1. Phép thử trước khi viết

- [ ] 1.1 Chạy `llama-server` bản Windows CUDA với một GGUF nhỏ, chuyển câu trả lời từng phần qua một NATS tạm; kiểm chứng: có số đo độ trễ đoạn đầu so với gọi thẳng, và huỷ giữa chừng làm model ngừng. Quá 100 ms thì dừng và sửa mục 7 của `design.md`
- [ ] 1.2 Dựng `audiobox` từ thư mục trống chỉ bằng repo và Internet; kiểm chứng: ghi lại đủ bước vào `recipe.json` nháp, và điểm của một bài nhạc khớp bản đang chạy

## 2. Đọc link và chọn máy

- [ ] 2.1 `hub/hf.py`: đọc link, chọn cách chạy, danh sách file, giấy phép, tìm bản GGUF; kiểm chứng: test cho "Cho biết kết quả trước khi tải", "Không chạy code lạ", "Giấy phép được nêu trước khi cài" xanh với dữ liệu thật đã lưu của ít nhất 8 repo khác loại
- [ ] 2.2 `hub/placement.py`: ước tính VRAM, điều kiện từng máy, tự chọn; kiểm chứng: test cho bốn yêu cầu đầu của `model-placement` xanh, không cần mạng

## 3. Chạy model

- [ ] 3.1 `hub/runner.py`: lớp `Served` với hai kiểu `llama` và `recipe`; kiểm chứng: các test vòng đời của năm adapter cũ xanh khi chạy trên lớp này
- [ ] 3.2 Năm công thức nhạc trong `recipes/`; kiểm chứng: test cho "Năm model nhạc cài được từ repo" xanh; chạy thật từng model trên GPU với cùng một bài nhạc rồi mới xoá adapter cũ
- [ ] 3.3 `hub/models.py`: kho `AIMODELS`, vòng đối chiếu, tải, dựng môi trường, chạy thử, gỡ; kiểm chứng: test cho "Máy tự tải và tự kiểm", "Đúng phiên bản đã xem", "Gỡ và chuyển máy", "Model khoá vào máy" xanh, gồm tắt worker giữa lúc tải
- [ ] 3.4 `hub hf-login` và `worker.json`; kiểm chứng: test cho "Model cần xin quyền" và "Chủ máy từ chối được" xanh, token không có trong nhật ký hay NATS

## 4. Đường gọi

- [ ] 4.1 `ai.<tên>.http` trong worker, dùng chung luật VRAM; kiểm chứng: test cho "Dùng chung card đồ hoạ an toàn" và "Dừng khi khách bỏ đi" xanh
- [ ] 4.2 Router: tìm tên trong hub trước, trả từng phần, embedding; kiểm chứng: test cho `hub-llm` xanh và toàn bộ test router cũ vẫn xanh
- [ ] 4.3 `/v1/admin/models...`; kiểm chứng: test cho "Chỉ quản trị viên đổi được" và mọi mã lỗi trong spec xanh

- [ ] 4.4 Bốn thay đổi ở mục 12 của `design.md`; kiểm chứng: test cho `hub-speed` xanh, và phép đo trên máy thật đạt cả bốn mức

## 5. Trang và tài liệu

- [ ] 5.1 Phần "Cài model" ở tab Model: ô dán link, danh sách bản nén, bảng từng máy, tiến độ, thử lại, chuyển máy, gỡ, danh sách công thức có sẵn; kiểm chứng: test trình duyệt đi hết đường dán link tới sẵn sàng, dùng được bằng bàn phím và trong cửa sổ hẹp
- [ ] 5.2 Tab "Dùng thử" chat được với model của hub; kiểm chứng: test trình duyệt xanh
- [ ] 5.3 `docs/API.md` và `docs/openapi.json`; kiểm chứng: `tests/test_docs.py` xanh

## 6. Kiểm và phát hành 1

- [ ] 6.1 Nhờ `security-reviewer` xem `hub/hf.py`, `hub/models.py`, `hub/runner.py` và đường quản trị; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH
- [ ] 6.2 Thêm vào `desktop.yml`: cài một GGUF dưới 200 MB rồi chat, trên Windows (CPU) và macOS; kiểm chứng: workflow xanh
- [ ] 6.3 Chạy *bài thử người lạ* trên máy có GPU thật, thêm một máy thứ hai để kiểm tự chọn và khoá máy; kiểm chứng: đủ bốn bước, không gõ lệnh nào, có ảnh chụp từng bước
- [ ] 6.4 Cài một GGUF trên Mac thật và gọi từ Windows; kiểm chứng: chạy bằng GPU của Mac. Chưa có Mac thì ghi rõ là chưa kiểm, không chặn bản Windows
