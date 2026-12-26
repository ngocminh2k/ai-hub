# Cài hub bằng một file

## Why

Người tải repo không khởi động được hub. Repo không có NATS, không tạo `nats.conf`, token, key hay tác vụ tự chạy. Lệnh mời máy khác còn đòi thư mục Git, nên bản ZIP không dùng được.

## What Changes

- Thêm `setup.bat`: từ một thư mục vừa giải nén tới lúc trang quản lý mở ra, không cần cài gì trước.
- Hub tự tải công cụ nó cần (`uv`, `nats-server`, `ffmpeg`), ghim phiên bản và kiểm mã băm.
- Thêm lệnh `hub init`: tạo token, cấu hình NATS có TLS, và hai key (gọi AI và quản trị).
- Chạy lại `setup.bat` là cách cập nhật và sửa chữa. Có cách gỡ.
- Worker chạy cả khi máy chưa có model nào, để chờ lệnh cài.
- Mời máy khác chạy được từ bản ZIP, không cần Git.
- Kiểm tự động trên một Windows sạch ở GitHub Actions.

Không làm trong đợt này: cài model, Flow, 9router, máy chủ chạy Linux hoặc macOS, ứng dụng có biểu tượng khay hệ thống.

## Capabilities

### New Capabilities

- `host-setup`: cài, cập nhật, kiểm tra và gỡ hub trên máy chủ.
- `machine-join`: máy tham gia hub cài từ bản ZIP và luôn chạy worker.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Mới: `setup.bat`, `setup.ps1`, `tools.json`, `hub/tools.py`, `hub/hostinit.py`, `.github/workflows/clean-windows.yml`.
- Sửa: `hub/pairing.py` (`bundle`), `hub/worker.py` (`main`), `hub/cli.py`, `join.ps1`, `README.md`.
- Máy chủ đang chạy cấu hình cũ: `setup.bat` giữ nguyên file cấu hình, token và key đang có.
