# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test dùng dịch vụ giả; không chạm Flow, 9router hay Docker thật. Task nào thêm đường dẫn API thì sửa luôn `docs/API.md`, `docs/openapi.json` và `tests/test_docs.py`.

Bản đầu: 2.2, phần Flow của 2.4, 3.1, 3.2 và 4.1. Phần 9router (1.2, 2.1, 2.3) và Muse (1.4, 2.5) sau bản đầu.

## 1. Phép thử trước khi viết

- [x] 1.1 Chạy riêng `flow_bridge.py`, không ứng dụng web và không Docker, tạo **một ảnh** thật sau khi người dùng đồng ý; kiểm chứng: có file ảnh, chỉ nghe `127.0.0.1`, đường hầm công khai tắt, và không đụng bản đang chạy. **Xong 2026-12-28: ảnh 2048×2048, 33 giây, cổng ngẫu nhiên trên 127.0.0.1, không có đường hầm trong file này**
- [ ] 1.2 Chạy 9router đúng như mục 5 của `design.md`, cổng khác, chặn Internet sau khi cài; kiểm chứng: `/v1/models` trả lời khi có key và 401 khi không, chỉ nghe `127.0.0.1`, không tạo gì trong `~/.9router`. Hỏng thì bỏ công tắc 9router khỏi đợt này
- [ ] 1.3 Chạy cầu nối Flow với ego lite trên một Mac; kiểm chứng: đọc được danh sách profile. Hỏng hoặc chưa có Mac thì công tắc Flow trên Mac ghi "chưa hỗ trợ"
- [ ] 1.4 Dịch và chạy worker Rust của Muse trên Windows, không Docker, một câu chat và một ảnh bằng tài khoản của người dùng sau khi họ đồng ý; kiểm chứng: có câu trả lời và file ảnh
- [x] 1.5 Viết lại mục 4 của `design.md` theo kết quả 1.1 (phần Muse viết sau 1.4)

## 2. Phần chạy

- [ ] 2.1 `services.json`, `hub/services.py` và phần chạy dịch vụ của vỏ Rust: tải, cài, trạng thái, nhận bản đang có, cập nhật và quay lại; kiểm chứng: test cho "Không đụng bản người dùng đang có", "Chỉ cài thứ đã ghim", "Tắt và cập nhật không mất dữ liệu" xanh
- [x] 2.2 `services/flow/bridge.py`, `gateway/flow.py`: ảnh, sửa ảnh, video, file kết quả, hàng chờ, chọn profile, cài ego lite; kiểm chứng: test với ego giả cho mọi điểm ở mục 4 và mọi mã lỗi xanh, một ảnh thật đi qua hub. **Xong 2026-12-28: một ảnh thật đi qua hub đang dùng, 32 giây. Video, sửa ảnh và cài ego lite chưa thử bằng dịch vụ thật**
- [ ] 2.3 9router; kiểm chứng: test cho "Bật 9router" và "Dịch vụ chỉ nghe trên máy chủ" xanh
- [ ] 2.4 Đường dẫn `/v1/admin/services…` theo mục 8, gửi key của 9router; kiểm chứng: test cho "Một công tắc để có dịch vụ" và mọi `reason` trong mục 8 xanh, toàn bộ test router cũ vẫn xanh

- [ ] 2.5 Muse, sau 1.4

## 3. Trang và tài liệu

- [x] 3.1 Mục "Dịch vụ": công tắc, tiến độ, danh sách việc phải làm tay; kiểm chứng: test trình duyệt cho "Dẫn từng bước cho việc phải làm tay" xanh (bản đầu: Flow)
- [ ] 3.2 `README.md` và `docs/`: bỏ câu "phải tự cài"; kiểm chứng: `tests/test_docs.py` xanh **Xong cho Flow**

## 4. Kiểm và phát hành

- [ ] 4.1 Nhờ `security-reviewer` xem `hub/services.py` và đường quản trị; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH. **Phần Flow đã xem 2026-12-28: 1 lỗi HIGH và 7 lỗi nhẹ hơn, đã sửa, mỗi lỗi có test**
- [ ] 4.2 Bật cả hai dịch vụ trên một máy không có Docker; kiểm chứng: một ảnh Flow và một câu chat 9router đi qua hub
- [ ] 4.3 Cài bản này lên máy chủ đang dùng thật, sau khi người dùng đồng ý; kiểm chứng: hub nhận bản Docker đang chạy, không dừng nó
