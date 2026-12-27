# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test không dùng `~/.nats-lan` thật (đặt `AI_HUB_DIR`), không chạm hub thật, không tạo tác vụ, luật tường lửa hay mục tự chạy thật.

Task nào thêm đường dẫn API thì sửa luôn `docs/API.md`, `docs/openapi.json` và danh sách trong `tests/test_docs.py`, nếu không bộ test sẽ đỏ.

**Ai giữ file nào:** `hub/worker.py`, `hub/registry.py`, `gateway/router.py` và `gateway/ui/` mỗi lúc chỉ một người sửa, tính cả đợt 2. Thứ tự chung ở mục 4 của `KE-HOACH.md`.

## 1. Nền

- [x] 1.1 `tools.json` và `hub/tools.py` theo mục 3 của `design.md`; kiểm chứng: test cho "Chỉ chạy công cụ đúng như đã ghim" xanh với máy tải giả, gồm file nén có `..`. **Đợt 2 cần task này**
- [x] 1.2 Phép thử: dựng Python rời kèm thư viện, chép sang thư mục có dấu và khoảng trắng, chỉ đọc, chạy router, registry và worker với một `nats-server` tạm, trên Windows và macOS của GitHub Actions; kiểm chứng: `/v1/models` trả lời ở cả hai và thư mục không có file mới. Hỏng thì sửa mục 2 của `design.md`
- [x] 1.3 Phép thử: ứng dụng Tauri rỗng mở hai tiến trình con và một tiến trình cháu, rồi bị giết (`taskkill /F`, `kill -9`), kể cả ngay lúc đang mở tiến trình con; kiểm chứng: trong 5 giây không còn tiến trình nào, trên cả hai hệ máy. Hỏng thì sửa mục 5 của `design.md`
- [x] 1.4 Vẽ mẫu giao diện: chọn vai trò, "Máy này", khay, và bốn mục của trang quản lý với đủ trạng thái trong `design.md` của đợt 2, mục 15; kiểm chứng: người dùng xem và đồng ý trước khi viết giao diện thật

## 2. Phần Python

- [x] 2.1 Tách `hub/pairing.py` thành hàm trả kết quả, thêm `python -m hub app …`, `init` và `adopt` trong `hub/hostinit.py`, quyền file trên Mac; kiểm chứng: test cho "Chạy lại không làm hỏng gì", "Mật khẩu của hub không bị lộ" xanh; `tests/test_pairing.py` cũ xanh không sửa
- [x] 2.2 Router: `/v1/hub`, chốt địa chỉ nguồn, dạng lỗi có `reason`, đọc thân của `PATCH`, `X-AI-Hub`, `not_installed`; kiểm chứng: test cho "Một key dùng từ mọi máy" xanh, toàn bộ test router cũ vẫn xanh
- [x] 2.3 Worker chạy khi chưa có model, `worker.json`, nhịp `ai.registry.machine` có `run_id`, registry nhớ theo `machine_id`, `GET /v1/machines`, `PATCH /v1/admin/machines/{id}`, cách đo trên Mac; kiểm chứng: test cho "Máy chưa có model vẫn là một phần của hub", "Không nhầm máy và không nhầm hub" và "Chỉnh máy từ xa" xanh
- [ ] 2.4 Dọn chỗ chỉ chạy trên Windows (đường dẫn môi trường Python, địa chỉ LAN, mDNS cạnh dịch vụ của macOS); kiểm chứng: toàn bộ test chạy trên macOS của GitHub Actions; test bị bỏ qua ngoài danh sách cho phép thì tính là hỏng (`AIHUB_REQUIRE_ALL=1`), gồm cả test trình duyệt
- [x] 2.5 `bundle()` theo manifest, `join.ps1` dùng `uv`; kiểm chứng: test cho "Dòng lệnh mời vẫn dùng được" xanh
- [x] 2.6 `/v1/admin/invite`, cổng 8132 nghe mọi card mạng; kiểm chứng: test cho "Tham gia bằng mã" xanh, gồm hai yêu cầu mời cùng lúc và cổng 8132 đang bị lệnh `invite` cũ giữ
- [x] 2.7 Kênh `@aihub` và `stop` cho registry, router, worker khi có `--app`; kiểm chứng: test gửi `stop` lúc đang có việc, việc chạy xong, kết quả đọc được
- [x] 2.8 Tailscale theo mục 13: `core.addresses()`, `discover` qua tailnet, `hub.json` nhiều địa chỉ, `ai.registry.hub`, tên MagicDNS trong `base_url`; kiểm chứng: test cho "Dùng được qua Tailscale" xanh với lệnh `tailscale` giả, gồm địa chỉ cũ nay thuộc máy khác và token không tới được máy đó
- [x] 2.9 Số lần thay và bản sao theo mục 18: `host.json`, `ai.hub.backup`, `host-backup.json`, `epoch` và `host_id` trong `/v1/hub`, `ai.registry.hub`, `hub.json`; kiểm chứng: test cho "Máy đã ghép giữ bản sao cấu hình" xanh, gồm lỡ một tin báo và bản sao của hub khác
- [x] 2.10 `app promote`, `ai.hub.retire`, worker theo số lớn nhất, máy chủ cũ tự dừng; kiểm chứng: test cho "Thay máy chủ" xanh với hai `nats-server` tạm, gồm máy cũ còn sống, máy cũ im lặng, hai máy cùng được thay, và hỏng giữa chừng

## 3. Ứng dụng

- [x] 3.1 (xong trên Windows và Mac của GitHub Actions 2026-12-28) Khung Tauri: một bản duy nhất, giữ tiến trình theo `processes.json`, `--guard`, nhật ký xoay, `--headless`; kiểm chứng: test cho "Giữ hub luôn chạy" xanh với tiến trình giả, trên cả hai hệ máy
- [ ] 3.2 (xong trên Windows; trên Mac phần không cửa sổ đã xanh, cửa sổ và khay chờ thử trên Mac thật ở 5.5) Khay hệ thống, tự chạy cùng máy, báo bản mới; kiểm chứng: test cho "Khay hệ thống cho biết tình trạng" và "Biết khi có bản mới" xanh, có ảnh chụp ba tình trạng
- [ ] 3.3 (xong trên Windows; trên Mac phần không cửa sổ đã xanh, cửa sổ và khay chờ thử trên Mac thật ở 5.5) Cửa sổ mở trang quản lý bằng link đăng nhập; kiểm chứng: test cho "Giao diện trong cửa sổ riêng" xanh, gồm key cũ trong `localStorage` và chương trình khác chiếm cổng 8131 khi router chết
- [ ] 3.4 (xong trên Windows; trên Mac phần không cửa sổ đã xanh, cửa sổ và khay chờ thử trên Mac thật ở 5.5) Kiểm cổng và ổ đĩa, màn hình chọn vai trò và "Máy này"; kiểm chứng: test cho "Chọn vai trò ở lần đầu" và "Dừng sớm và nói rõ khi không chạy được" xanh
- [x] 3.5 (xong trên Windows và Mac của GitHub Actions 2026-12-28) Tham gia bằng mã trong ứng dụng (cần 2.6 và 2.7), gồm `AI_HUB_HEADLESS_PAIR_PORT` chỉ khi `--headless`; kiểm chứng: hai hồ sơ `--headless` ghép được với nhau trên một máy
- [ ] 3.6 (code và test với tác vụ giả xong; còn thử với NATS thật và tác vụ thật) Nhận hub đang chạy bằng tác vụ Windows; kiểm chứng: test cho "Hub dựng tay từ trước" xanh với tác vụ giả (`tests/faketasks.ps1`), gồm đường quay lại
- [ ] 3.7 (bộ cài dựng, cài, mở cửa sổ, cài đè và gỡ xanh trên GitHub Actions 2026-12-28; còn thử tay UAC) **Chặn phát hành:** trước khi có bước tường lửa này, máy chủ đã nghe ở `0.0.0.0`. Bộ cài Windows: NSIS cho riêng người dùng, WebView2 ngoại tuyến, `--firewall`, gỡ; kiểm chứng: test cho "Hỏi quyền ít nhất và giải thích trước" và "Gỡ được" xanh
- [x] 3.8 (xong trên Mac của GitHub Actions 2026-12-28) `.dmg` ký ad-hoc, `NSLocalNetworkUsageDescription`, "Chuẩn bị gỡ"; kiểm chứng: `codesign --verify --deep --strict` đạt trước và sau lần chạy đầu
- [x] 3.9 (xong trên Windows và Mac của GitHub Actions 2026-12-28) Nút "Biến máy này thành máy chủ" ở "Máy này", hộp xác nhận nêu ngày của bản sao và thứ không mang theo được, khay báo khi máy chủ đã đổi (cần 2.10); kiểm chứng: ba hồ sơ `--headless` trên một máy, giết máy chủ, thay, máy thứ ba tự nối sang

## 4. Giao diện và tài liệu

- [x] 4.1 Trang quản lý theo mẫu đã duyệt: Tổng quan đọc `/v1/machines`, thẻ "Dùng từ phần mềm khác", thẻ "Mở từ máy khác" (link, QR), nút Mời, tên hub trên tiêu đề, đường nối LAN hay Tailscale của từng máy, "chưa cài" khác "hỏng"; bỏ link cứng tới cổng 18610 khi Muse chưa cài và câu nhắc Docker; kiểm chứng: test cho "Hub trống vẫn dễ hiểu" và "Chỉ cho người dùng cách gọi hub" xanh trong trình duyệt, dùng được bằng bàn phím
- [ ] 4.2 Viết lại đầu `README.md` cho người lạ: tải, mở, dùng, ảnh chụp, cách qua SmartScreen và Gatekeeper, cách dùng qua Tailscale, và việc hub không dành cho Internet công khai; phần vận hành chuyển xuống dưới; kiểm chứng: một người ngoài dự án tải, mở và thấy hub chạy mà không hỏi (đủ bốn bước thì kiểm ở task 6.3 của đợt 2) **Đã viết lại 2026-12-28; ảnh chụp đã có; còn thiếu một người ngoài thử thật**
- [x] 4.3 `release.json`, `setup.bat`, `setup.command`; kiểm chứng: test cho "Người tải cả repo" xanh. **Đã viết, xanh trên Windows (21 test); xanh trên Mac 2026-12-28; địa chỉ và mã băm điền khi phát hành**

## 5. Kiểm và phát hành

- [x] 5.1 (xanh trên cả hai 2026-12-28) Workflow `desktop.yml` trên `windows-2025` và `macos-15`: build, cài (`/S`; chép `.app` từ DMG), chạy `--headless`, gọi `/v1/models`, ghép một worker, giết vỏ, cài đè, gỡ, so lại cấu hình từng byte, phủ "Một file cài cho mỗi hệ máy". Action ghim theo SHA, quyền mặc định chỉ đọc, `cargo build --locked`; kiểm chứng: xanh trên cả hai
- [x] 5.2 Nhờ `security-reviewer` xem phần Rust, `hub/tools.py`, `hub/hostinit.py`, `bundle()` và phần quyền trong router; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH **Xong 28/12/2026: hai lỗi nặng và sáu lỗi nhẹ hơn; bảy lỗi đã sửa kèm test, một ghi thành giới hạn đã biết (chép ổ đĩa máy chủ)**
- [ ] 5.3 Thử tay trên Windows thật, máy chưa có VC++ và tài khoản thường: SmartScreen, UAC đồng ý và từ chối, đăng nhập lại trong 60 giây, "Nhẹ khi không dùng"; kiểm chứng: có số đo và ảnh. Riêng mức bộ nhớ và CPU không đạt thì ghi lại, không chặn phát hành
- [ ] 5.4 Cài lên máy chủ đang dùng thật, sau khi người dùng đồng ý; kiểm chứng: các máy, model và phần mềm cũ chạy như trước
- [ ] 5.5 Thử bản Mac trên một Mac thật: khay, quyền mạng, tự chạy, số bộ nhớ GPU, ghép với Windows; kiểm chứng: có ảnh chụp. Chưa có Mac thì bản Mac ghi rõ là bản thử, không chặn bản Windows
- [ ] 5.6 Thử tay qua Tailscale giữa hai máy ở hai mạng khác nhau: tự tìm thấy hub, ghép bằng mã, mở trang bằng link trên điện thoại, chat, rồi mang laptop về LAN và ra lại; kiểm chứng: không lần nào phải gõ địa chỉ hay ghép lại. Sau đó tắt máy chủ, biến laptop ở xa thành máy chủ rồi bật lại máy cũ: máy cũ tự thành máy tham gia, có ghi đường nối là thẳng hay qua DERP
