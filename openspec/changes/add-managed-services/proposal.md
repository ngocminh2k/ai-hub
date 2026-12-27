# Bật Flow và 9router ngay trên trang

## Why

Hub chuyển tiếp yêu cầu tới `muse-flow2api` và 9router, nhưng bắt người dùng tự tìm, tự cài và tự nối chúng. Tải repo hub về thì tạo ảnh, tạo video và chat qua nhà cung cấp trên mạng đều không có.

## What Changes

- Trang quản lý có mục "Dịch vụ" với công tắc cho **Google Flow** và **9router**. Bật thì máy chủ tự tải bản đã ghim, tự cài, tự chạy và tự nối key.
- **Code của Flow và Muse nằm trong repo này** (từ `muse-flow2api`, MIT, giữ dòng bản quyền). Không tải repo khác, không cần Docker.
- Google Flow chạy thẳng trên Windows. Trên Mac thì theo kết quả phép thử 1.3.
- Những bước chỉ con người làm được (đăng nhập Google, đăng nhập nhà cung cấp) hiện thành danh sách việc, mỗi việc có trạng thái thật.
- Dịch vụ người dùng đã tự cài được nhận và dùng luôn, không cài đè.

Không làm trong đợt này: nhập tài khoản hàng loạt, xuất mã mời và chia tài khoản qua nhiều proxy của `muse-flow2api`, model D3, dịch vụ chạy trên máy khác máy chủ.

## Capabilities

### New Capabilities

- `managed-services`: cài, chạy, theo dõi, cập nhật và tắt các dịch vụ đi kèm.

### Modified Capabilities

Không có. Repo công khai chưa có spec nền nào.

## Impact

- Bản đầu (Flow): `services/flow/`, `gateway/flow.py`, `gateway/ui/services.js`.
- Sau bản đầu (9router): `services.json`, `services/9router/` (file khoá phiên bản), `hub/services.py`, `gateway/ui/services.js`.
- Sửa: `gateway/router.py` (đường dẫn quản trị, key của 9router), `tools.json` (thêm Node), `desktop/` (chạy thêm tiến trình của dịch vụ), `README.md`, `docs/`.
- Cần `add-desktop-app` hoàn thành.
