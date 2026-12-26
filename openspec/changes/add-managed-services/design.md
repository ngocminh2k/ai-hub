# Thiết kế

## Context

`muse-flow2api` gồm một ứng dụng web (cổng 18610) và một cầu nối điều khiển trình duyệt ego lite (cổng 18701). Cách cài hiện nay chạy ứng dụng trong Docker.

Đã thử ngày 2026-12-26, commit `c1be0bb`, trên Windows 11: `uv` tạo môi trường Python 3.12 theo `requirements.txt`, chạy `desktop/backend_entry.py`. Ứng dụng lên, `/readyz`, `/admin` và `/v1/models` trả lời, có `flow-image` và `flow-video`. Không có worker Rust, chưa nối cầu, chưa tạo ảnh.

9router là gói npm (MIT), cần Node 20.18.1 trở lên. Mặc định nó nghe `0.0.0.0`.

## Goals / Non-Goals

**Goals:** một công tắc; không cần Docker, Node hay Python cài sẵn; không đụng bản người dùng đang có.

**Non-Goals:** chép code của hai dự án vào repo này; thay trang quản trị riêng của chúng.

## Decisions

### 1. Tải bản ghim, không chép code vào repo
`services.json` ghi nguồn, phiên bản và SHA-256. `muse-flow2api` lấy từ ZIP của một commit cụ thể; 9router lấy từ npm với file khoá phiên bản. Cập nhật là một thay đổi có người xem trong repo này.
Đã cân nhắc: git submodule (bản ZIP của GitHub không kèm nó), chép thẳng code vào (phải tự theo repo gốc ở hai nơi).

### 2. Danh sách dịch vụ cố định
Trang chỉ bật được dịch vụ có tên trong `services.json`. API nhận tên, không nhận địa chỉ hay câu lệnh.

### 3. Chạy bằng cơ chế đã có
Ứng dụng AI Hub chạy và giữ tiến trình của dịch vụ như với NATS và router. Python chỉ ghi tên dịch vụ được bật; ứng dụng lấy câu lệnh từ `services.json` đi kèm, nên không ai đưa câu lệnh lạ vào được. Code nằm ở `services/<tên>/<phiên bản>/`, dữ liệu ở `services/<tên>/data/`, nên cập nhật không chạm dữ liệu. Phiên bản cũ được giữ lại một bản để quay lại.

### 4. Flow
Hai tiến trình: ứng dụng và cầu nối. Hub sinh key và token, đặt `FLOW_BRIDGE_URL=http://127.0.0.1:18701/generate` và `MUSE2API_HOME` tới thư mục dữ liệu, rồi trỏ `AI_ROUTER_MUSE_ENV` của router vào file `.env` đó. Trên Windows, ego lite cài bằng winget (`CitroLabs.EgoLite`); trên Mac dùng bộ cài `.dmg` của hãng. Cả hai chỉ chạy sau khi người dùng bấm đồng ý vì đó là phần mềm của bên thứ ba.
Trạng thái từng bước lấy từ `/v1/models` và cầu nối: đã cài ego lite, đã có profile, profile đã đăng nhập, đã chọn profile.

### 5. 9router
Node bản zip trong `tools.json`, `npm ci` vào thư mục dịch vụ, chạy với `--host 127.0.0.1 --no-browser --skip-update`. Chỉ router của hub nói chuyện với nó, nên nó không được nghe ra LAN.

### 6. Nhận bản đang có
Trước khi cài, hub hỏi cổng của dịch vụ. Có đúng dịch vụ đó trả lời thì ghi là "đang dùng bản của bạn", không cài, không tắt, không gỡ. Cổng do phần mềm khác giữ thì báo tên phần mềm.

## Risks / Trade-offs

- [Google đổi giao diện Flow làm cầu nối hỏng] → lỗi hiện đúng ở dịch vụ Flow; sửa ở `muse-flow2api` rồi nâng bản ghim.
- [Tạo video tốn credit thật] → bài kiểm chỉ tạo ảnh; video chỉ thử khi người dùng cho phép.
- [Tài khoản Google có thể bị hạn chế khi dùng tự động] → nói rõ trên trang trước khi bật.
- [Hai trang quản trị] → hub có link mở trang của dịch vụ, không làm lại chức năng của nó.

## Migration Plan

Máy đang chạy bản Docker: hub nhận bản đó, không đổi gì. Muốn chuyển thì dừng bản Docker, bật công tắc, chép thư mục dữ liệu cũ sang. Quay lại: tắt công tắc, chạy lại Docker.

## Open Questions

- **Muse trên Windows không Docker** chưa được thử. Đường chính của Muse dùng file `muse-noise-worker.exe`. Repo `muse-flow2api` đã có bước tạo file này trong workflow bản desktop, nhưng chưa phát hành file nào. Hướng đề xuất: phát hành nó ở đó rồi ghim trong `services.json`. Chưa quyết thì đợt này chỉ làm Flow; công tắc ghi rõ là Google Flow.
