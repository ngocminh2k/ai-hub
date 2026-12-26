# Bật Flow và 9router ngay trên trang

## Why

Hub chuyển tiếp yêu cầu tới `muse-flow2api` và 9router, nhưng bắt người dùng tự tìm, tự cài và tự nối chúng. Tải repo hub về thì tạo ảnh, tạo video và chat qua nhà cung cấp trên mạng đều không có.

## What Changes

- Trang quản lý có mục "Dịch vụ" với công tắc cho **Google Flow** và **9router**. Bật thì máy chủ tự tải bản đã ghim, tự cài, tự chạy và tự nối key.
- Google Flow chạy thẳng trên Windows, không cần Docker. Trên Mac thì theo kết quả phép thử 1.3.
- Những bước chỉ con người làm được (đăng nhập Google, đăng nhập nhà cung cấp) hiện thành danh sách việc, mỗi việc có trạng thái thật.
- Dịch vụ người dùng đã tự cài được nhận và dùng luôn, không cài đè.

Không làm trong đợt này: chat, ảnh và video của Muse (chưa thử khi không có worker Rust, xem Open Questions trong `design.md`), model D3, dịch vụ chạy trên máy khác máy chủ.

## Capabilities

### New Capabilities

- `managed-services`: cài, chạy, theo dõi, cập nhật và tắt các dịch vụ đi kèm.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Mới: `services.json`, `hub/services.py`, `gateway/ui/services.js`.
- Sửa: `gateway/router.py` (đường dẫn quản trị, trạng thái "chưa cài"), `tools.json` (thêm Node), `desktop/` (chạy thêm tiến trình của dịch vụ), `README.md`, `docs/`.
- Cần `add-desktop-app` hoàn thành.
