# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test không dùng `~/.nats-lan` thật, không chạm hub thật, không tạo tác vụ hay luật tường lửa thật.

## 1. Công cụ

- [ ] 1.1 Viết `tools.json` (`uv`, `nats-server`, `ffmpeg`, `llama-server` bản CUDA và CPU) và `hub/tools.py` với `ensure()`; kiểm chứng: test cho "Chỉ chạy công cụ đúng như đã ghim" và "Lần trước bị cắt ngang" xanh với một máy tải giả. **Làm xong task này trước khi đợt 2 bắt đầu dùng nó**
- [ ] 1.2 Tải thật cả bốn công cụ một lần; kiểm chứng: mã băm khớp và từng file chạy được với `--version`

## 2. Dựng hub

- [ ] 2.1 Lệnh `hub init`: token, `nats.conf`, TLS, hai key, dùng lại `host_setup`; kiểm chứng: test cho "Chạy lại không làm hỏng gì", "Mật khẩu của hub không bị lộ" xanh với một `nats-server` tạm
- [ ] 2.2 Key quản trị trong router: 403 với key thường ở `/v1/admin/...`; kiểm chứng: test cho "Hai mức quyền" xanh, và toàn bộ test router cũ vẫn xanh
- [ ] 2.3 `setup.bat` và `setup.ps1`: kiểm trước, tải `uv`, dựng `.venv`, `hub init`, bốn tác vụ, tường lửa, mở trang; kiểm chứng: test chạy script với lệnh tác vụ và tường lửa giả (cách làm của `tests/faketasks.ps1`)
- [ ] 2.4 `setup.bat -Uninstall`; kiểm chứng: test cho "Gỡ được" xanh

## 3. Máy tham gia

- [ ] 3.1 `bundle()` chạy không cần Git; kiểm chứng: test cho "Mời được từ bản ZIP" xanh
- [ ] 3.2 Worker chạy khi chưa có model và báo thông tin máy; kiểm chứng: test cho "Máy chưa có model vẫn là một phần của hub" xanh
- [ ] 3.3 `join.ps1` dùng `uv` thay cho winget, luôn tạo tác vụ worker; kiểm chứng: test cho "Máy mới không cần cài gì trước" xanh, và các test cũ của `join.ps1` vẫn xanh

## 4. Trang và tài liệu

- [ ] 4.1 Danh sách máy lấy từ thông tin máy, và "chưa cài" khác "hỏng"; kiểm chứng: test cho "Hub trống vẫn dễ hiểu" xanh trong trình duyệt
- [ ] 4.2 Viết lại đầu `README.md` cho người lạ: ba bước để chạy, ảnh trang quản lý; phần vận hành chuyển xuống dưới; kiểm chứng: người chưa biết gì về hub làm theo được

## 5. Kiểm và phát hành

- [ ] 5.1 Workflow `clean-windows.yml`: giải nén ZIP trên `windows-latest` vào thư mục có dấu, chạy `setup.ps1`, gọi `/v1/models`, mời và ghép ngay trên máy đó bằng một thư mục người dùng khác, chạy `setup.ps1` lần hai, gỡ; kiểm chứng: workflow xanh
- [ ] 5.2 Nhờ `security-reviewer` xem `setup.ps1`, `hub/tools.py`, `hub init`, `bundle()` và phần quyền trong router; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH
- [ ] 5.3 Chạy `setup.bat` trên hub đang dùng thật, sau khi người dùng đồng ý; kiểm chứng: các máy, model và phần mềm cũ vẫn chạy như trước
