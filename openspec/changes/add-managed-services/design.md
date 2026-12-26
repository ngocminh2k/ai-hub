# Thiết kế

## Context

`muse-flow2api` gồm một ứng dụng web (cổng 18610) và một cầu nối điều khiển trình duyệt ego lite (cổng 18701). Cách cài hiện nay chạy ứng dụng trong Docker.

Đã thử ngày 2026-12-26, commit `c1be0bb`, trên Windows 11: `uv` tạo môi trường Python 3.12 theo `requirements.txt`, chạy `desktop/backend_entry.py`. Ứng dụng lên, `/readyz`, `/admin` và `/v1/models` trả lời, có `flow-image` và `flow-video`. Không có worker Rust, chưa nối cầu, chưa tạo ảnh.

9router là gói npm (MIT). Đã đọc gói bản 0.6.5, chưa chạy: lệnh `9router` tự chuyển sang chế độ khay khi không có màn hình dòng lệnh, mở server tách khỏi tiến trình cha, và tự chạy `npm install` thêm gói không ghim, cả lúc cài lẫn lúc chạy. Mặc định nó dùng mật khẩu quản trị cố định và không đòi key. Vì vậy hub không chạy lệnh đó.

## Goals / Non-Goals

**Goals:** một công tắc; không cần Docker, Node hay Python cài sẵn; không đụng bản người dùng đang có.

**Non-Goals:** chép code 9router vào repo này; thay trang quản trị riêng của chúng.

## Decisions

### 1. Flow và Muse nằm trong repo, 9router tải bản ghim
**Đổi ngày 2026-12-27:** chủ sản phẩm yêu cầu hub đứng độc lập. `services/flow/` giữ phần code lấy từ `muse-flow2api`, kèm `LICENSE` và một dòng ghi commit gốc:
- **Flow trước.** `tools/flow_bridge.py` (khoảng 2.300 dòng) chỉ dùng thư viện chuẩn Python. Hub gọi thẳng nó, nên có thể không cần ứng dụng web của bên kia. Phép thử 1.1 xác nhận.
- **Muse sau.** Lấy phần chat, ảnh, video và worker Rust; workflow của repo này dịch worker cho Windows và Mac. Dùng tài khoản của chính người dùng. Không lấy phần nhập tài khoản hàng loạt, xuất mã mời và kho proxy.
- Trang của hub đảm nhận việc chọn profile và xem ảnh, video.
- Bản sửa ở repo gốc được đưa sang bằng một thay đổi có người xem, theo commit đã ghi.

Mục 3 tới 8 bên dưới viết cho cách cũ (tải bản ghim cho cả hai). **Phải viết lại phần Flow ở mục 4 và 7 sau phép thử 1.1, trước khi viết code.**

9router vẫn tải bản ghim:

`services.json` ghi, cho mỗi dịch vụ: `title`, `version`, `platforms`, `files` (cùng dạng với `tools.json`), `python` hoặc `node`, `processes` (cùng dạng với `processes.json`), `port`, `probe`, `media`, `todo`. Cập nhật là một thay đổi có người xem trong repo này.
- 9router: `services/9router/package.json` và `package-lock.json` nằm trong repo này, gồm cả gói SQLite nó cần.
- Môi trường Python cài từ file khoá có mã băm, với `--require-hashes --no-build`.
Đã cân nhắc: git submodule (bản ZIP của GitHub không kèm nó), chép 9router vào (code lớn, đổi nhanh, không phải của mình).

### 2. Danh sách dịch vụ cố định
Trang chỉ bật được dịch vụ có tên trong `services.json`: `flow`, `9router`. API nhận tên, không nhận địa chỉ hay câu lệnh.

### 3. Ai làm gì
Router tải và cài (`hub/services.py`); vỏ Rust chạy và giữ tiến trình như với NATS và router. Hai bên nói chuyện qua kênh `@aihub` có sẵn (đợt 1, mục 4):
- Router → vỏ: `{"services": [{"name": "flow", "version": "…", "run": true}]}`, gửi lại toàn bộ mỗi khi đổi và khi router khởi động.
- Vỏ → router: `{"cmd": "services", "state": [{"name": "flow", "processes": [{"id", "state", "reason"}]}]}`.
Vỏ lấy câu lệnh từ `services.json` đi kèm gói cài, nên không ai đưa câu lệnh lạ vào được. Hub chạy không có ứng dụng (tác vụ Windows cũ) thì công tắc trả 409 `needs_app`.

Trên đĩa: `~/.nats-lan/services/<tên>/<phiên bản>/` cho code, `~/.nats-lan/services/<tên>/data/` cho dữ liệu và `.env`, cùng quyền file với token. `~/.nats-lan/services/enabled.json` ghi `{"<tên>": {"enabled", "version", "previous"}}`, thay file một lần (atomic).

Mỗi dịch vụ xử lý một việc một lúc: bật, tắt và cập nhật xếp hàng.

| `state` | Nghĩa |
|---|---|
| `off` | chưa bật |
| `installing` | kèm `step` và `steps` |
| `needs_action` | đang chạy, còn việc phải làm tay |
| `running` | dùng được |
| `external` | đang dùng bản của người dùng |
| `failed` | kèm bước hỏng và lý do |
| `unsupported` | hệ máy này chưa hỗ trợ |

### 4. Flow
Hai tiến trình: ứng dụng, rồi cầu nối. Hub tạo `.env` trong thư mục dữ liệu:

| Biến | Giá trị | Vì sao |
|---|---|---|
| `MUSE2API_HOST` | `127.0.0.1` | file mẫu đặt `0.0.0.0` |
| `MUSE2API_KEY` | ngẫu nhiên 32 byte | để trống thì nó tự tạo và in ra nhật ký |
| `FLOW_BRIDGE_TOKEN` | ngẫu nhiên 32 byte | |
| `FLOW_BRIDGE_URL` | `http://127.0.0.1:18701/generate` | |
| `MUSE2API_HOME` | thư mục dữ liệu | |

Tính năng đường hầm công khai của nó phải tắt (task 1.1 xác nhận). Router hiện chọn đường dẫn `.env` một lần lúc khởi động. Sửa để mỗi yêu cầu chọn lại: `flow` đang do hub quản lý (theo `enabled.json`) thì đọc `.env` này; còn lại thì đọc `AI_ROUTER_MUSE_ENV` hoặc chỗ mặc định như hiện nay. Nhờ vậy bật, tắt không phải khởi động lại router.

ego lite: Windows cài bằng `winget install -e --id CitroLabs.EgoLite --scope user --silent`; trang nói rõ đây là phần mềm của bên thứ ba, **hub không ghim được mã băm** vì địa chỉ tải không gắn phiên bản, và chỉ cài sau khi người dùng đồng ý. Máy không có winget thì trang đưa link trang chủ. Trên Mac dùng bộ cài `.dmg` của hãng, người dùng tự cài.

Việc phải làm tay, đọc từ `/v1/models` và cầu nối: đã có ego lite → đã có profile → profile đã đăng nhập → đã chọn profile.

### 5. 9router
Node 24 LTS bản zip, ghim trong `tools.json`. `npm ci --ignore-scripts` vào thư mục phiên bản. Chạy thẳng server, không qua lệnh `9router`:

```text
node node_modules/9router/app/custom-server.js
HOSTNAME=127.0.0.1  PORT=20128  DATA_DIR=<dữ liệu>  REQUIRE_API_KEY=true
INITIAL_PASSWORD, JWT_SECRET, API_KEY_SECRET = ngẫu nhiên 32 byte
```

- Không có `npm` trong `PATH` của tiến trình.
- `DATA_DIR` riêng, để không dùng chung dữ liệu với 9router người dùng đã cài.
- Router gửi key của 9router ở mỗi yêu cầu, đọc từ `AI_ROUTER_9ROUTER_KEY_FILE`. Không có file thì không gửi gì, như hiện nay. Đòi key để trang web lạ mở trên máy chủ không gọi được nó.
- Mật khẩu trang quản trị hiện được trên trang của hub, che cho tới khi bấm.

**Cách chạy này chưa được thử.** Task 1.2 phải chạy được nó khi đã chặn Internet sau lúc cài. Không được thì bỏ công tắc 9router khỏi đợt này và chỉ nhận bản người dùng tự cài.

### 6. Nhận bản đang có
Trước khi cài, hub hỏi `probe` ở cổng của dịch vụ. Có đúng dịch vụ đó trả lời mà không phải tiến trình do vỏ mở thì `state` là `external`: không cài, không tắt, không gỡ, và router giữ nguyên cách nối hiện tại. Cổng do phần mềm khác giữ thì 409 `port_in_use` kèm tên phần mềm.

### 7. Cập nhật và quay lại
Dừng dịch vụ → ghi `updating: {"from", "to"}` vào `enabled.json` → chép `data/` sang `data.bak-<phiên bản cũ>/`, trừ các thư mục ảnh và video → chạy bản mới. Các thư mục đó khai trong `services.json` ở trường `media`. Sẵn sàng thì bỏ `updating`. Không sẵn sàng trong 60 giây, hoặc khởi động lên thấy còn `updating`, thì dừng, thay mọi thứ trong `data/` bằng bản lưu **trừ các thư mục `media`, để nguyên**, chạy lại phiên bản cũ, và trang nói cập nhật không thành công. Bản lưu chưa chép xong (không có dấu `.ok`) thì dữ liệu gốc còn nguyên, chỉ cần chạy lại bản cũ. Phải trả lại cả dữ liệu, vì bản mới có thể đã đổi định dạng. Giữ một phiên bản cũ. Bản lưu dữ liệu bị xoá ở lần cập nhật thành công kế tiếp.

### 8. API
Dùng key của hub, bật tắt được từ mọi máy; dạng lỗi theo đợt 1, mục 11. Riêng việc **đăng nhập** Google và nhà cung cấp phải làm trên màn hình máy chủ, vì trình duyệt của Flow chạy ở đó và trang riêng của hai dịch vụ chỉ nghe `127.0.0.1`. Trang mở ở máy khác nói rõ "làm bước này trên <tên máy chủ>" thay cho link không mở được.

| Đường dẫn | Việc |
|---|---|
| `GET /v1/admin/services` | `{"services": [{"name", "title", "state", "step", "steps", "error", "version", "update": "<phiên bản>"\|null, "admin_url", "todo": [{"id", "title", "help", "done"}]}]}` |
| `POST /v1/admin/services/{tên}` `{"enabled": true, "accept_third_party": true}` | 202; bật hoặc tắt. Flow cần `accept_third_party` khi phải cài ego lite, thiếu thì 409 `needs_consent` |
| `POST /v1/admin/services/{tên}/update` | 202 |
| `POST /v1/admin/services/{tên}/retry` | 202 |

Lỗi: 404 `no_such_service`; 409 `needs_app`, `needs_consent`, `external`, `port_in_use`, `unsupported`, `busy`. Trang hỏi mỗi 2 giây khi đang cài, 10 giây khi có việc phải làm tay, và ngừng hỏi khi mục "Dịch vụ" không mở.

## Risks / Trade-offs

- [Google đổi giao diện Flow làm cầu nối hỏng] → lỗi hiện đúng ở dịch vụ Flow; sửa ở `muse-flow2api` rồi nâng bản ghim.
- [Tạo video tốn credit thật] → bài kiểm chỉ tạo ảnh; video chỉ thử khi người dùng cho phép.
- [Tài khoản Google có thể bị hạn chế khi dùng tự động] → nói rõ trên trang trước khi bật.
- [Hai trang quản trị] → hub có link mở trang của dịch vụ, không làm lại chức năng của nó.
- [ego lite không ghim được] → ngoại lệ duy nhất của luật "chỉ cài thứ đã ghim"; người dùng phải đồng ý riêng.

## Migration Plan

Máy đang chạy bản Docker: hub nhận bản đó, không đổi gì. Muốn chuyển thì dừng bản Docker, bật công tắc, chép thư mục dữ liệu cũ sang. Quay lại: tắt công tắc, chạy lại Docker.

## Open Questions

- **Worker Rust của Muse trên Windows không Docker** chưa được thử. Thử ở task 1.4 trước khi lấy phần Muse sang.
