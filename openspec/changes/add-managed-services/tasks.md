# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test dùng dịch vụ giả; không chạm Flow, 9router hay Docker thật.

Cần trước: `add-desktop-app` hoàn thành.

## 1. Phép thử trước khi viết

- [ ] 1.1 Chạy `muse-flow2api` không Docker cùng cầu nối của nó, tạo **một ảnh** thật sau khi người dùng đồng ý; kiểm chứng: có file ảnh, và không đụng bản đang chạy
- [ ] 1.2 Cài 9router từ npm bằng Node bản zip vào một thư mục riêng, cổng khác; kiểm chứng: `/v1/models` trả lời, và chỉ nghe `127.0.0.1`
- [ ] 1.3 Chạy cầu nối Flow với ego lite trên một Mac; kiểm chứng: đọc được danh sách profile. Hỏng hoặc chưa có Mac thì công tắc Flow trên Mac ghi "chưa hỗ trợ"

## 2. Phần chạy

- [ ] 2.1 `services.json` và `hub/services.py`: tải, cài, trạng thái, nhận bản đang có; kiểm chứng: test cho "Không đụng bản người dùng đang có", "Chỉ cài thứ đã ghim", "Tắt và cập nhật không mất dữ liệu" xanh
- [ ] 2.2 Google Flow; kiểm chứng: test cho "Bật Google Flow trên máy sạch" xanh với ego lite giả
- [ ] 2.3 9router; kiểm chứng: test cho "Bật 9router" và "Dịch vụ chỉ nghe trên máy chủ" xanh
- [ ] 2.4 Đường dẫn `/v1/admin/services...` và trạng thái "chưa cài" trong `/v1/models`; kiểm chứng: test router xanh

## 3. Trang và tài liệu

- [ ] 3.1 Mục "Dịch vụ": công tắc, tiến độ, danh sách việc phải làm tay; kiểm chứng: test trình duyệt cho "Dẫn từng bước cho việc phải làm tay" xanh
- [ ] 3.2 `README.md` và `docs/`: bỏ câu "phải tự cài"; kiểm chứng: `tests/test_docs.py` xanh

## 4. Kiểm và phát hành

- [ ] 4.1 Nhờ `security-reviewer` xem `hub/services.py` và đường quản trị; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH
- [ ] 4.2 Bật cả hai dịch vụ trên một máy không có Docker; kiểm chứng: một ảnh Flow và một câu chat 9router đi qua hub
- [ ] 4.3 Cài bản này lên máy chủ đang dùng thật, sau khi người dùng đồng ý; kiểm chứng: hub nhận bản Docker đang chạy, không dừng nó
