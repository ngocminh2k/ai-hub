# Ứng dụng AI Hub cho Windows và Mac

## Why

Người tải repo không khởi động được hub: không có NATS, không có gì tạo cấu hình, token, key hay cách tự chạy. Người dùng muốn một ứng dụng thật: một file cài, biểu tượng ở khay hệ thống, và giao diện trong cửa sổ riêng.

## What Changes

- Ứng dụng **AI Hub** viết bằng Rust (Tauri): `.exe` cho Windows, `.dmg` cho Mac chip Apple. Mang sẵn mọi thứ hub cần, không bắt cài thêm gì.
- Lần đầu mở hỏi một câu: máy này làm **máy chủ** hay **tham gia hub có sẵn**. Cùng một file cài cho mọi máy.
- Biểu tượng khay hệ thống: trạng thái, mở giao diện, mời máy, khởi động lại, tự chạy cùng máy, thoát.
- Ứng dụng giữ các tiến trình của hub luôn chạy, thay cho các tác vụ Windows tạo tay.
- Tham gia hub bằng cách gõ mã 8 số trong ứng dụng. Dòng lệnh mời cũ vẫn dùng được trên Windows.
- Một key cho mọi việc, một link đăng nhập cho mỗi thiết bị. Quản lý được hub từ máy nào trong LAN hoặc Tailscale cũng được.
- Chạy qua Tailscale: tự tìm hub, tự đổi đường khi laptop ra khỏi nhà.
- Mỗi máy và mỗi hub có mã riêng, để không bao giờ nhầm máy, nhầm hub.
- Máy chủ hỏng thì biến một máy đã ghép thành máy chủ bằng một nút; các máy khác tự nối sang, không ghép lại.
- Danh sách máy có cả máy chưa có model (`GET /v1/machines`).
- Bản cài được build và kiểm tự động trên Windows sạch và macOS sạch.
- `setup.bat` và `setup.command` trong repo: tải bản cài ghi trong `release.json`, kiểm mã băm rồi chạy, cho người tải cả repo.

Không làm trong đợt này: viết lại phần lõi bằng Rust, Mac chip Intel, Linux, tự cập nhật ngầm, HTTPS, mở hub ra Internet công khai, máy dự phòng tự thay máy chủ, cài model, Flow, 9router.

## Capabilities

### New Capabilities

- `desktop-app`: cài, khay hệ thống, cửa sổ, giữ tiến trình, gỡ.
- `host-setup`: dựng hub lần đầu, giữ cấu hình cũ, một key dùng từ mọi máy, thay máy chủ.
- `machine-join`: tham gia hub từ ứng dụng qua LAN hoặc Tailscale, không nhầm máy, và máy chưa có model vẫn là một phần của hub.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Mới: `desktop/` (Rust), `desktop/processes.json`, `tools.json`, `hub/tools.py`, `hub/hostinit.py`, `release.json`, `bundle-manifest.json` (tạo lúc build), `setup.bat`, `setup.command`, `.github/workflows/desktop.yml`.
- Sửa: `hub/pairing.py`, `hub/worker.py`, `hub/registry.py`, `hub/core.py`, `hub/vram.py`, `hub/cli.py`, `gateway/router.py`, `gateway/ui/`, `docs/`, `join.ps1`, `README.md`.
- Tham khảo: phần `desktop/` của `muse-flow2api` (MIT) đã làm khay hệ thống, cửa sổ và giữ tiến trình con bằng Tauri 2.
- Hub đang chạy bằng tác vụ Windows vẫn chạy được như cũ cho tới khi chủ máy chuyển sang ứng dụng.
