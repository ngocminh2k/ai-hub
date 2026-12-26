# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test không dùng `~/.nats-lan` thật, không chạm hub thật, không tạo tác vụ, luật tường lửa hay mục tự chạy thật.

## 1. Nền

- [ ] 1.1 `tools.json` (`uv`, `nats-server`, `ffmpeg`, `llama-server`; Windows CUDA, Windows CPU, Mac chip Apple) và `hub/tools.py` với `ensure()`; kiểm chứng: test cho "Chỉ chạy công cụ đúng như đã ghim" xanh với một máy tải giả. **Làm xong trước khi đợt 2 dùng nó**
- [ ] 1.2 Phép thử: dựng bản Python rời kèm thư viện, chép sang thư mục có dấu, chạy router, registry và worker với một `nats-server` tạm, trên cả Windows và macOS của GitHub Actions; kiểm chứng: `/v1/models` trả lời ở cả hai. Hỏng thì sửa mục 2 của `design.md`
- [ ] 1.3 Vẽ mẫu giao diện: màn hình chọn vai trò, "Máy này", khay, và năm mục của trang quản lý; kiểm chứng: người dùng xem và đồng ý trước khi viết giao diện thật

## 2. Phần Python

- [ ] 2.1 `hub init`: token, `nats.conf`, TLS, hai key, dùng lại `host_setup`; kiểm chứng: test cho "Chạy lại không làm hỏng gì" và "Mật khẩu của hub không bị lộ" xanh
- [ ] 2.2 Key quản trị trong router và `POST /v1/admin/invite` chỉ cho chính máy chủ; kiểm chứng: test cho "Hai mức quyền" và "Tham gia bằng mã" xanh, toàn bộ test router cũ vẫn xanh
- [ ] 2.3 Worker chạy khi chưa có model và báo thông tin máy, gồm cách đo trên Mac; kiểm chứng: test cho "Máy chưa có model vẫn là một phần của hub" xanh
- [ ] 2.4 Dọn chỗ chỉ chạy trên Windows (đường dẫn môi trường Python, tìm địa chỉ LAN, trả lời mDNS cạnh dịch vụ của macOS); kiểm chứng: toàn bộ test chạy được chạy trên macOS của GitHub Actions
- [ ] 2.5 `bundle()` không cần Git, `join.ps1` dùng `uv`; kiểm chứng: test cho "Dòng lệnh mời vẫn dùng được" xanh

## 3. Ứng dụng

- [ ] 3.1 Khung Tauri trong `desktop/`: một bản chạy duy nhất, giữ tiến trình theo `processes.json`, dừng sạch; kiểm chứng: test cho "Giữ hub luôn chạy" xanh với tiến trình giả, trên cả hai hệ máy
- [ ] 3.2 Khay hệ thống và tự chạy cùng máy; kiểm chứng: test cho "Khay hệ thống cho biết tình trạng" xanh, có ảnh chụp ba tình trạng
- [ ] 3.3 Cửa sổ mở trang quản lý và tự đăng nhập, link ngoài mở bằng trình duyệt; kiểm chứng: test cho "Giao diện trong cửa sổ riêng" xanh, key không có trong lịch sử
- [ ] 3.4 Màn hình chọn vai trò, tham gia bằng mã, "Máy này", nhận hub đang chạy bằng tác vụ Windows; kiểm chứng: test cho "Chọn vai trò ở lần đầu" và "Hub dựng tay từ trước" xanh
- [ ] 3.5 Bộ cài `.exe` cho riêng người dùng, luật tường lửa, gỡ; `.dmg` ký ad-hoc với lời giải thích quyền mạng cục bộ; kiểm chứng: test cho "Hỏi quyền ít nhất và giải thích trước" và "Gỡ được" xanh

## 4. Giao diện và tài liệu

- [ ] 4.1 Trang quản lý theo mẫu đã duyệt, "chưa cài" khác "hỏng"; kiểm chứng: test cho "Hub trống vẫn dễ hiểu" xanh trong trình duyệt, dùng được bằng bàn phím
- [ ] 4.2 Viết lại đầu `README.md` cho người lạ: tải, mở, dùng, ảnh chụp, cách qua cảnh báo SmartScreen và Gatekeeper; phần vận hành chuyển xuống dưới; kiểm chứng: người chưa biết gì về hub làm theo được
- [ ] 4.3 `setup.bat` và `setup.command`; kiểm chứng: test cho "Người tải cả repo" xanh

## 5. Kiểm và phát hành

- [ ] 5.1 Workflow `desktop.yml`: build hai bản, cài trên máy sạch, chọn vai trò không cần bấm, gọi `/v1/models`, ghép một worker, cài đè, gỡ; kiểm chứng: xanh trên `windows-latest` và `macos-latest`
- [ ] 5.2 Nhờ `security-reviewer` xem phần Rust, `hub/tools.py`, `hub init`, `bundle()` và phần quyền trong router; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH
- [ ] 5.3 Đo "Nhẹ khi không dùng" trên Windows thật; kiểm chứng: có số đo
- [ ] 5.4 Cài lên máy chủ đang dùng thật, sau khi người dùng đồng ý; kiểm chứng: các máy, model và phần mềm cũ chạy như trước
- [ ] 5.5 Thử bản Mac trên một Mac thật: khay, quyền mạng, tự chạy, ghép với Windows; kiểm chứng: có ảnh chụp. Chưa có Mac thì bản Mac ghi rõ là bản thử, không chặn bản Windows
