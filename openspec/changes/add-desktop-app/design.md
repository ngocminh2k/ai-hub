# Thiết kế

## Context

Hub có bốn tiến trình: NATS (Go), registry, router và worker (Python). Trên máy chủ hiện nay chúng chạy bằng tác vụ Windows tạo tay. Người dùng muốn ứng dụng có khay hệ thống và giao diện, cho Windows và Mac.

Phần Python ít dính vào Windows: đã có nhánh riêng cho `route print` và `icacls`; còn phải thêm cách đo bộ nhớ trên Mac và đường dẫn `.venv/bin`. NATS, `uv` và `llama.cpp` đều phát hành bản Mac chip Apple.

## Goals / Non-Goals

**Goals:** một file cài cho mỗi hệ máy; một giao diện dùng chung cho cửa sổ và trình duyệt; phần Rust nhỏ, chỉ lo việc của vỏ.

**Non-Goals:** đưa luật điều phối, hàng đợi hay API sang Rust.

## Decisions

### 1. Vỏ Rust, lõi Python
Rust lo: cài đặt, khay hệ thống, cửa sổ, chọn vai trò, mở và giữ tiến trình. Python lo: ghép máy, điều phối, API, chạy model.
Vì sao không đưa lõi sang Rust: đo ngày 2026-12-26, hub thêm 2–4 ms mỗi yêu cầu, và chọn máy trong 100 máy mất 0,02 ms. Chỗ chậm thật là cách chờ và cách nối, sửa ở đợt 2 (`hub-speed`). Máy chạy model nhạc vẫn cần Python.
Đã cân nhắc: ứng dụng khay bằng Python đóng gói PyInstaller. Bỏ: không có sẵn cửa sổ, bộ cài và khay cho cả hai hệ máy như Tauri, và `muse-flow2api` đã chứng minh đường Tauri chạy được.

### 2. Mang sẵn, không tải lúc cài
Gói cài gồm: code của hub, một bản Python rời kèm thư viện, `nats-server`, `uv`. Vì vậy cài xong chạy được cả khi không có Internet. `ffmpeg`, `llama-server` và môi trường của từng model chỉ tải khi cần, qua `hub/tools.py`.
`tools.json` ghi cho mỗi công cụ và mỗi hệ máy: phiên bản, địa chỉ, SHA-256. Bước build và lúc chạy dùng chung file này.

### 3. Ứng dụng giữ tiến trình
`processes.json` liệt kê tiến trình theo vai trò (máy chủ: NATS, registry, router, worker; máy tham gia: worker), kèm cách kiểm sống. Thoát bất ngờ thì mở lại sau 2 giây, lâu dần tới 60 giây khi hỏng liên tục. Ứng dụng tắt thì mọi tiến trình con tắt theo: Windows dùng Job Object, Mac dùng nhóm tiến trình.
Đóng cửa sổ chỉ ẩn xuống khay và giải phóng cửa sổ, nên bình thường chỉ còn phần Rust nhỏ. "Thoát" mới dừng hub, có hỏi lại khi máy đang có việc.

### 4. Một giao diện
Cửa sổ của máy chủ mở chính trang quản lý ở `http://127.0.0.1:8131/`, tự đăng nhập. Máy khác mở cùng trang đó bằng trình duyệt. Không viết giao diện thứ hai.
Ứng dụng đưa key quản trị vào `sessionStorage` bằng đoạn mã khởi tạo của cửa sổ, chỉ cho đúng địa chỉ đó. Key không nằm trong địa chỉ trang. Trang **không** được cấp quyền gọi lệnh của Tauri.
Ứng dụng có hai màn hình riêng, rất nhỏ: chọn vai trò lần đầu, và "Máy này" trên máy tham gia (trạng thái, model đang giữ, thư mục model, có nhận lệnh cài không).

### 5. Việc chỉ làm được tại máy chủ
Mời máy cần hiện mã. Router thêm `POST /v1/admin/invite`, chỉ nhận từ chính máy chủ và cần key quản trị. Trang trên máy khác vẫn chỉ hướng dẫn cách mời, như quyết định cũ.

### 6. Khay hệ thống
Biểu tượng có ba dạng: chạy tốt, cần chú ý, đã dừng; khác nhau cả hình lẫn màu. Thực đơn: dòng trạng thái, Mở AI Hub, Mời máy (chỉ máy chủ), Khởi động lại, Chạy cùng máy tính, Mở thư mục nhật ký, Thoát.

### 7. Nơi để file
Chương trình ở chỗ của bộ cài. Cấu hình và key vẫn ở `~/.nats-lan`, nên máy đã ghép không phải ghép lại. Thư mục model do người dùng chọn lúc đầu, vì có thể tới hàng trăm GB. Cập nhật chỉ thay chương trình.

### 8. Không ghi đè cấu hình
`hub init` chỉ tạo file còn thiếu trong `~/.nats-lan`. Cài mới thì bắt buộc TLS ngay từ đầu. Dùng lại `host_setup`.

### 9. Quyền của hệ điều hành
- **Windows:** cài cho riêng người dùng, không cần quyền quản trị. Máy chủ hỏi đúng một lần để mở cổng 4222, 8131, 8132 (TCP) và 5353 (UDP) cho mạng con.
- **Mac:** hệ thống hỏi quyền "Mạng cục bộ" ở lần đầu (từ macOS 15), và có thể hỏi cho phép nhận kết nối. Ứng dụng giải thích trước khi hộp thoại hiện, và phát hiện khi bị từ chối.

### 10. Ký ứng dụng
Bản đầu chưa ký bằng chứng chỉ trả tiền. Windows sẽ hiện SmartScreen, Mac sẽ chặn cho tới khi người dùng bấm "Open Anyway". Bản Mac vẫn phải ký kiểu ad-hoc. Trang tải ghi rõ các bước và mã SHA-256. Muốn hết cảnh báo thì cần tài khoản Apple Developer 99 USD mỗi năm và chứng chỉ ký cho Windows: xem mục 5 của `KE-HOACH.md`.

### 11. Cập nhật
Thực đơn báo khi có bản mới và mở trang tải. Chạy bộ cài mới đè lên là xong. Tự cập nhật để sau, vì cần giữ khoá ký ở GitHub.

## Risks / Trade-offs

- [Ứng dụng sập thì hub dừng] → phần Rust không chạy code của model hay của trang; tự mở lại khi đăng nhập; test cố ý giết từng tiến trình.
- [Phần mềm diệt virus chặn ứng dụng chưa ký] → mã nguồn và bước build công khai, có SHA-256; ghi cách xử lý.
- [Chưa có máy Mac thật để thử] → GitHub Actions có macOS chip Apple, kiểm được cài, chạy, ghép và API. Khay, quyền mạng và GPU phải thử trên máy thật trước khi phát hành bản Mac. Bản Windows không chờ bản Mac.
- [Cổng đã có phần mềm khác] → kiểm trước khi tạo gì, nêu tên phần mềm.
- [Đường dẫn có dấu tiếng Việt] → có trong scenario, vì trước đây đã từng hỏng ở đây.

## Migration Plan

Hub đang chạy bằng tác vụ Windows: ứng dụng nhận ra, hỏi có chuyển không. Đồng ý thì tắt các tác vụ đó (không xoá) rồi tự chạy hub với cấu hình cũ. Quay lại: thoát ứng dụng, bật lại các tác vụ.

## Open Questions

Không có câu hỏi nào chặn việc viết code. Việc mua chứng chỉ ký chỉ ảnh hưởng bước phát hành.
