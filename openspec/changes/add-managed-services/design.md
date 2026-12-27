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

Bản đầu có Flow. 9router và Muse làm sau; hub vẫn dùng bản người dùng tự cài như hiện nay.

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
**Viết lại ngày 2026-12-28 theo kết quả phép thử 1.1.** `flow_bridge.py` chạy một mình, không Docker, không ứng dụng web, tạo được ảnh 2048×2048 trong 33 giây. Nó chỉ dùng thư viện chuẩn Python, nên **Flow chạy ngay trong router**: không tiến trình riêng, không cổng riêng, không token riêng, không cần vỏ Rust. Mục 3 (trừ bảng `state`), 6 và 7 chỉ còn áp dụng cho 9router.

**Code.** `services/flow/`: `bridge.py` là phần điều khiển ego lite lấy từ `tools/flow_bridge.py` (bỏ máy chủ HTTP và `.env`), kèm `LICENSE` và dòng ghi commit gốc `8eb5696`. `gateway/flow.py` là phần nối với router.

**Bật.** `~/.nats-lan/flow/settings.json`: `{"v": 1, "enabled": false, "profiles": [{"id", "name"}]}`, thay file một lần. Bật thì router tự làm `flow-image` và `flow-video`. Tắt thì chuyển tiếp tới muse-studio như trước, nên người đang dùng bản riêng không bị đổi gì. Mặc định tắt. Trên Mac: `unsupported`, tới khi task 1.3 có kết quả.

**Gọi model.** Cách gọi giữ đúng như `docs/API.md` mục 5 và 6 đang mô tả cho `flow-*`: cùng trường, cùng giá trị mặc định, cùng mã lỗi, cùng dạng trả lời. Chỉ khác:
- Đang bận thì **chờ tới lượt** trong hạn `timeout` của yêu cầu, thay vì báo bận ngay. Hết hạn mà chưa tới lượt: ảnh trả 429, video thành `failed`, cả hai nói rõ chưa tạo gì. Tối đa 10 việc chờ, quá thì 429.
- Việc đã tới lượt có đủ hạn `timeout` của nó, không trừ thời gian đã chờ.
- Mã video có dạng `flow-<32 hex>`, để router biết việc nào của mình. File ảnh, video cũng có tên `flow-<32 hex>.<đuôi>`.
- Không gửi lại tự động khi đã bấm tạo: có thể mất credit hai lần.

**Lưu.** `~/.nats-lan/flow/media/` cho file, `~/.nats-lan/flow/tasks/<mã>.json` cho việc video. Router khởi động lại thì việc video đang dở thành `failed` với lý do `interrupted`. File đã tạo không tự xoá. File mẫu nằm trong thư mục tạm, xoá ngay sau việc.

**File mẫu** nhận data URL, base64, hoặc link `/v1/media/flow-…` của chính hub. Link khác trả 422 `remote_media_not_allowed`, giống chat của hub: router không tải hộ địa chỉ người khác đưa. Tài liệu nói rõ điểm khác này so với Muse.

**Chọn profile.** Mỗi lần hỏi đều đọc danh sách thật từ ego lite, theo `id` nên đổi tên không mất. Chưa chọn cái nào thì không dùng cái nào.

**ego lite** cài bằng `winget install -e --id CitroLabs.EgoLite --scope user --silent`, chỉ khi có `accept_third_party`. Trang nói rõ đây là phần mềm của Citro Labs và **hub không ghim được mã băm**. Máy không có winget thì đưa link trang chủ. ego lite đang tắt thì hub mở nó, và nó không được tắt theo hub.

**Việc phải làm tay** (`todo`), theo thứ tự: `ego` đã cài ego lite → `profile` có profile → `selected` đã chọn profile → `signed_in` có ít nhất một profile đã chọn đăng nhập được. Mục cuối đọc từ lần kiểm hoặc lần tạo gần nhất của từng profile; nút "Kiểm tra" mở trang Flow bằng profile đó tới khi thấy ô nhập rồi đóng, **không tạo gì**. Hub không tự mở trình duyệt để kiểm theo chu kỳ.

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

**Phần của Flow trong bản đầu:**

| Đường dẫn | Việc |
|---|---|
| `GET /v1/admin/services` | chỉ có `flow`. Thêm `profiles`: `[{"id", "name", "selected", "missing", "status": null\|"ok"\|"not_signed_in"\|"no_access"\|"no_credits"\|"needs_consent"\|"error", "message", "checked_at"}]`, và `third_party`: `{"name", "maker", "url", "installed", "can_install"}`. `todo[].done` là true, false, hoặc `null` khi chưa biết. Không mở trình duyệt |
| `POST /v1/admin/services/flow` `{"enabled", "accept_third_party"?}` | 202 cùng đối tượng dịch vụ |
| `PUT /v1/admin/services/flow/profiles` `{"ids": ["…"]}` | 200 cùng đối tượng dịch vụ; `id` lạ thì 422 `unknown_profile` |
| `POST /v1/admin/services/flow/check` `{"id"}` | 200 cùng đối tượng dịch vụ sau khi kiểm xong; đang tạo thì 409 `busy` |

Cập nhật của Flow đi cùng hub, nên không có `/update`. `retry` là gửi lại lệnh bật.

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
