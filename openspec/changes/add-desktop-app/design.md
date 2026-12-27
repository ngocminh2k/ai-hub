# Thiết kế

## Context

Hub có bốn tiến trình: NATS (Go), registry, router và worker (Python). Trên máy chủ hiện nay chúng chạy bằng tác vụ Windows tạo tay. Người dùng muốn ứng dụng có khay hệ thống và giao diện, cho Windows và Mac.

Phần Python ít dính vào Windows: đã có nhánh riêng cho `route print` và `icacls`. Còn phải thêm: đo bộ nhớ trên Mac, đường dẫn `.venv/bin`, khoá quyền file trên Mac (`_lock` hiện thoát ngay khi không phải Windows), và `SO_REUSEPORT` cho mDNS trên Mac.

Mục nào ghi **(chưa thử)** là suy luận; task được nêu phải thử nó trước khi viết tiếp.

## Goals / Non-Goals

**Goals:** một file cài cho mỗi hệ máy; một giao diện dùng chung cho cửa sổ và trình duyệt; phần Rust nhỏ, chỉ lo việc của vỏ.

**Non-Goals:** đưa luật điều phối, hàng đợi hay API sang Rust; máy dự phòng tự thay máy chủ; chuyển một máy sang **hub khác** với vai trò khác trong ứng dụng (thay máy chủ của cùng một hub thì có, mục 18); đưa hub ra Internet công khai.

## Decisions

### 1. Vỏ Rust, lõi Python
Rust lo: cài đặt, khay hệ thống, cửa sổ, chọn vai trò, mở và giữ tiến trình. Python lo: ghép máy, điều phối, API, chạy model.
Vì sao không đưa lõi sang Rust: đo ngày 2026-12-26, hub thêm 2–4 ms mỗi yêu cầu, và chọn máy trong 100 máy mất 0,02 ms. Chỗ chậm thật là cách chờ và cách nối, sửa ở đợt 2 (`hub-speed`).
Đã cân nhắc: ứng dụng khay bằng Python đóng gói PyInstaller. Bỏ: không có sẵn cửa sổ, bộ cài và khay cho cả hai hệ máy như Tauri.

### 2. Mang sẵn, không tải lúc cài
Gói cài gồm: code của hub, Python rời kèm thư viện, `nats-server`, `uv`. Trên Windows thêm bộ cài WebView2 ngoại tuyến (`offlineInstaller`, khoảng 200 MB; cả bộ cài 339 MB, đo 28/12/2026) và ba DLL `msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll` (llama.cpp cần mà không kèm; đặt trong `bin\`. Python rời chỉ có hai file `vcruntime140`; `msvcp140.dll` lấy từ thư mục `VC\Redist` của Visual Studio Build Tools lúc build, không chép từ System32). `llama-server`, `ffmpeg` và môi trường của từng model tải khi cần, qua `hub/tools.py`.

| | Windows (NSIS, `currentUser`) | Mac (`.app` trong `.dmg`) |
|---|---|---|
| Chương trình | `%LOCALAPPDATA%\AI Hub\` | `/Applications/AI Hub.app` |
| `nats-server`, `uv` | `bin\` | `Contents/MacOS/` |
| Python rời và thư viện | `python\` | `Contents/Resources/python/` |
| Code hub (`hub`, `gateway`, `adapters`, `docs`, `join.ps1`, `run-worker.ps1`, `run-loop.ps1`, `pair.ps1`, `requirements.txt`, `tools.json`) | `app\` | `Contents/Resources/app/` |

Luật khi chạy:
- Gói cài là **chỉ đọc**. Python chạy với `-B` và `-s`, không ghi `.pyc` vào gói: ghi vào `.app` làm hỏng chữ ký.
- Bước build ký từng file Mach-O bên trong trước, ký `.app` sau cùng. CI chạy `codesign --verify --deep --strict` trước **và sau** lần chạy đầu.
- Môi trường của tiến trình con dựng từ danh sách cho phép: biến hệ thống cần thiết (`PATH` hệ thống, `SystemRoot`, `TEMP`, `HOME`/`USERPROFILE`, `LOCALAPPDATA`, ngôn ngữ) cộng biến do ứng dụng đặt. `PYTHON*`, `AI_HUB_*`, `AI_ROUTER_*`, `LLAMA_*`, `HF_*` có sẵn của người dùng bị bỏ. Lý do cụ thể: `AI_HUB_URL` sót lại sẽ thắng thông tin ghép máy (`hub/core.py`, `connect`).
- `minimumSystemVersion` của Mac là 13.3, bằng mức tối thiểu của bản `llama-server` cho Mac.

Thư viện cài lúc build bằng `uv pip install --require-hashes --no-build`. Dòng `--only-binary :all:` trong `requirements.txt` bị `uv` bỏ qua (đã thử), nên phải truyền `--no-build` trên lệnh.

### 3. `tools.json`: phần mềm bên thứ ba đã ghim
Bước build và lúc chạy dùng chung file này. Mỗi mục: `{"version", "license", "files": {"<nền tảng>": [{"url", "sha256", "bytes"}]}}`. Một nền tảng có thể cần nhiều file; tất cả giải nén vào cùng thư mục.

| Công cụ | Nền tảng | File | SHA-256 |
|---|---|---|---|
| python-build-standalone `20261215` | `windows` | `cpython-3.13.18+20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz` | `8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932` |
| | `macos` | `cpython-3.13.18+20261215-aarch64-apple-darwin-install_only_stripped.tar.gz` | `d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8` |
| nats-server `v2.15.4` | `windows` | `nats-server-v2.15.4-windows-amd64.zip` | `77775b4a249eaceb3c582c3332cd8861ad0588fbdfaef07107cacb8ab601530e` |
| | `macos` | `nats-server-v2.15.4-darwin-arm64.tar.gz` | `d66e8400b8451259f3908b7098e3df59942de32266503c71ae04132b381de783` |
| uv `0.14.0` | `windows` | `uv-x86_64-pc-windows-msvc.zip` | `4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f` |
| | `macos` | `uv-aarch64-apple-darwin.tar.gz` | `9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1` |
| llama.cpp `b13368` | `windows-cuda13` | `llama-b13368-bin-win-cuda-13.5-x64.zip` (230 MB) | `587ec596e095bfdfa796197e47a8cd7116e580bf654d853f46fa5dd6e4efe70e` |
| | | `cudart-llama-bin-win-cuda-13.5-x64.zip` (426 MB) | `c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba` |
| | `windows-cuda12` | `llama-b13368-bin-win-cuda-12.4-x64.zip` (390 MB) | `3295675782a69300436556f588fc56c3bd09200c6c9a259aca1114c0bcd56654` |
| | | `cudart-llama-bin-win-cuda-12.4-x64.zip` (391 MB) | `8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6` |
| | `windows-cpu` | `llama-b13368-bin-win-cpu-x64.zip` | `6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f` |
| | `macos` | `llama-b13368-bin-macos-arm64.tar.gz` | `615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c` |

Các mã băm đã đối chiếu với GitHub ngày 2026-12-26. Không dùng `releases/latest` của llama.cpp: bản "latest" không có file chương trình. `ffmpeg` được ghim khi làm công thức nhạc cần nó.

Bản `llama-server` cho Windows: driver ≥ 580 và compute capability ≥ 7.5 → `windows-cuda13`; nếu không, driver ≥ 551.61 → `windows-cuda12`; còn lại → `windows-cpu`.

`hub/tools.py` có `ensure(name, platform, progress=None) -> Path`:
1. Đã có `~/.nats-lan/tools/<tên>/<phiên bản>-<nền tảng>/.ok` thì trả đường dẫn ngay. Công cụ đi kèm gói cài thì trả đường dẫn trong gói.
2. Tải vào `<file>.part`, đủ `bytes` thì băm, sai thì xoá và báo `ToolError("hash", tên)`.
3. Giải nén vào thư mục tạm cùng ổ; từ chối mục có đường dẫn tuyệt đối, `..` hoặc symlink trỏ ra ngoài. Đổi tên thư mục, ghi `.ok` cuối cùng.
4. Có khoá file để hai tiến trình không cùng cài. `ToolError` có các lý do: `hash`, `network`, `disk_full`, `unpack`.

### 4. `processes.json`: danh sách tiến trình
Đi kèm ứng dụng, chỉ đọc. Mỗi mục:

```json
{"id": "router", "roles": ["host"], "exe": "{python}", "args": ["-B", "-s", "{app}/gateway/router.py", "--app"],
 "cwd": "{app}", "env": {"AI_GATEWAY_HOST": "{bind}", "AI_GATEWAY_PORT": "{router_port}", "AI_ROUTER_KEY_FILE": "{state}/router-key.txt"},
 "after": ["nats"], "ready": "line", "stop": "line", "stop_seconds": 10}
```

Biến thay được: `{python}`, `{bin}`, `{app}`, `{state}`, `{bind}`, `{nats_port}`, `{router_port}`, `{pair_port}`. Khối `release` ở đầu file giữ địa chỉ hỏi bản mới và trang tải. Không chạy qua shell. Không để token hay key trong `args` hay `env`; tiến trình tự đọc file.

| `id` | Vai trò | `after` | Sẵn sàng khi | Cách dừng |
|---|---|---|---|---|
| `nats` | máy chủ | | nối TCP được tới `127.0.0.1:4222` | Mac `SIGTERM`; Windows kết thúc tiến trình, sau khi mọi tiến trình Python đã dừng |
| `registry` | máy chủ | `nats` | dòng `ready` | dòng `stop` |
| `router` | máy chủ | `nats` | dòng `ready`, phát sau khi đã giữ được cổng | dòng `stop` |
| `worker` | cả hai | `nats` (nếu là máy chủ) | dòng `ready`, phát sau khi nối được hub | dòng `stop` |

**Kênh nói chuyện** là stdin và stdout của tiến trình con, mỗi thông điệp một dòng. Không mở thêm cổng hay file.
- Con → vỏ: `@aihub {"v":1,"state":"ready|degraded","reason":null,"jobs":[{"id":"…","model":"…"}]}`, gửi mỗi khi đổi. Dòng không bắt đầu bằng `@aihub ` là nhật ký.
- Vỏ → con: `{"v":1,"cmd":"stop"}`. Con thôi nhận việc, chờ việc đang chạy tối đa `stop_seconds`, rồi thoát. Quá hạn thêm 2 giây thì vỏ kết thúc nó.
- Mọi tiến trình Python trong `processes.json` có cờ `--app`; con chỉ dùng kênh này khi có cờ đó. Vỏ chỉ tính là sẵn sàng khi nhận đúng khung `@aihub` có `state: "ready"`; dòng chữ router đang in trước khi giữ cổng không được tính. Chạy bằng tác vụ Windows như cũ thì không đổi gì.

**Mở lại:** thoát bất ngờ thì chờ 2, 4, 8, 16, 32, rồi 60 giây; chạy ổn 60 giây thì đếm lại từ đầu. Ba lần liên tiếp không sẵn sàng thì khay chuyển sang "cần chú ý" và nêu tên phần hỏng, vẫn tiếp tục thử. Thoát với mã 78 (cấu hình sai) thì không thử lại. Thoát với mã 79 (vai trò của máy đã đổi, mục 18) thì vỏ dừng mọi tiến trình, gọi lại `app status`, rồi mở các tiến trình của vai trò mới.

**Nhật ký:** `~/.nats-lan/logs/<id>.log`, xoay ở 10 MiB, giữ 3 bản. Không ghi prompt, câu trả lời, token hay key.

### 5. Dừng sạch, kể cả khi vỏ bị giết
- **Windows:** việc đầu tiên trong `main`, trước khi WebView2 khởi động, vỏ tự đưa **chính nó** vào một Job Object `KILL_ON_JOB_CLOSE` và giữ handle duy nhất. Mọi tiến trình con cháu tự thuộc job. Chỉ đưa các tiến trình của hub vào job là chưa đủ: vỏ bị giết khoảng 30 ms sau khi mở thì sót `msedgewebview2.exe` ở 14 trên 60 lần; đưa cả vỏ vào thì 0 trên 300 (đã thử 2026-12-27). Mỗi tiến trình trong `processes.json` có thêm job lồng riêng, để dừng một mình nó thì con cháu của nó cũng hết.
- Chương trình cần sống lâu hơn vỏ (trình duyệt mở link, bộ cài bản mới) phải được mở **ngoài** job, nếu không sẽ đóng theo ứng dụng **(chưa thử, task 3.1)**.
- **Mac:** hệ thống **không** giết tiến trình con khi cha chết, và nhóm tiến trình một mình không đủ. Vì vậy vỏ không mở tiến trình con trực tiếp, mà mở chính nó với `--guard <fd> -- <lệnh>`, mỗi tiến trình một bản. `--guard` giữ đầu đọc của một pipe, đầu ghi **chỉ** vỏ có (đặt close-on-exec để không con cháu nào thừa kế). Nó mở lệnh thật trong một nhóm tiến trình riêng, cho lệnh thật dùng thẳng stdin và stdout của mình, và thoát với cùng mã. Pipe đóng nghĩa là vỏ đã chết: nó gửi `SIGTERM` tới nhóm, 3 giây sau `SIGKILL`, rồi thoát. Lệnh thật tự thoát hay bị giết thì nó cũng dọn nhóm như vậy trước khi thoát, để không sót `llama-server` khi chỉ mình worker chết. Nó chuyển `SIGTERM`, `SIGINT`, `SIGHUP` thành lệnh dừng nhóm. Riêng `--guard` bị `kill -9` thì lệnh nó canh vẫn sống; chấp nhận, vì không ai làm vậy do vô tình. Người canh có trước tiến trình được canh, nên không có khoảng hở lúc vừa mở.
- Tiến trình cháu (`llama-server`, `serve.py`) không được tự tách nhóm.

### 6. Khoá "một bản duy nhất" và cổng
Dùng plugin `single-instance`. Thứ tự lần mở đầu: gọi `app status` → nếu `adoptable` thì đi đường nhận hub cũ (mục 9), nơi cổng bận là bình thường → nếu không, vỏ kiểm cổng 4222, 8131, 8132 (TCP) trước khi tạo gì; có người giữ thì tra tên chương trình và dừng ở màn hình lỗi. Máy tham gia không kiểm cổng nào. Cổng 5353 dùng chung được nên không kiểm. Router trên Windows đặt `allow_reuse_address = False` để không chia cổng với chương trình khác. Mất cổng sau khi đã kiểm thì router thoát với mã 78 và lý do `port_in_use`.

### 7. Cửa sổ và tự đăng nhập
Cửa sổ của máy chủ mở chính trang quản lý ở `http://127.0.0.1:8131/`. Không viết giao diện thứ hai.
- Vỏ chỉ mở trang sau khi **router do chính nó mở** báo `ready`. Router thoát thì vỏ thay trang bằng màn hình "Đang khởi động lại…" có sẵn trong ứng dụng.
- Vỏ mở trang bằng **link đăng nhập** (mục 10), cùng cách với mọi máy khác. Không có đường đăng nhập riêng cho cửa sổ.
- Trang **không** có quyền gọi lệnh Tauri nào. Chỉ các màn hình đóng gói sẵn được cấp quyền, khai trong `capabilities`.
- Điều hướng hoặc mở cửa sổ mới tới địa chỉ khác: chặn; `http(s)` thì mở bằng trình duyệt.

**Kiểu giao diện** (chủ sản phẩm duyệt 2026-12-27): đúng như [`mockup.html`](mockup.html), dùng chung cho trang quản lý và ba màn hình của ứng dụng.
- Hình chính là **thanh bộ nhớ của từng máy**, dài theo số GB; mỗi model đang nạp là một khối dài theo bộ nhớ nó chiếm. Màn hình hẹp thì mỗi thanh dài hết bề ngang.
- Màu chỉ dành cho khối model (chat, nhạc, ảnh) và cho trạng thái. Nút chính màu đen trên nền sáng, trắng trên nền tối. Trạng thái luôn có chữ, không chỉ có màu.
- Tiêu đề trang nói thẳng tình trạng: "Mọi thứ đang dùng được", "PC-A mất liên lạc 3 phút".
- Phông Be Vietnam Pro (OFL) đi kèm trong `gateway/ui/fonts/`, router phục vụ ở `/ui/fonts/`. Trang không gọi ra Internet.
- Số nào hub chưa biết thì không vẽ và không đoán: model không khai bộ nhớ hiện tên dưới thanh, không thành khối.

Ứng dụng có ba màn hình riêng: chọn vai trò, "Máy này", và "Đang khởi động lại / lỗi".

**"Máy này"** có trên **mọi** máy, mở từ khay: trạng thái nối, đang nối hub nào qua đường nào, tên máy, card đồ hoạ và bộ nhớ, thư mục model, nhận lệnh cài hay không, chạy cùng máy tính, nơi để file. Tên máy và việc nhận lệnh cài đổi được cả từ trang quản lý (mục 11); thư mục model và tự chạy thì chỉ đổi được ngay trên máy đó, vì phải chọn thư mục và chạm vào hệ điều hành.

### 8. Lệnh máy đọc được cho phần ghép và dựng hub
`hub/pairing.py` hiện dùng `print`, `input` và `sys.exit`. Tách phần làm việc thành hàm trả kết quả hoặc ném `HubError(reason, message)`; lệnh cũ giữ nguyên chữ in ra. Vỏ gọi `python -m hub app <việc>`, đưa một dòng JSON qua stdin, nhận một dòng JSON:

| Việc | Vào | Ra khi được | `reason` khi hỏng |
|---|---|---|---|
| `status` | `{}` | `{"role": "host"\|"worker"\|null, "adoptable": bool, "models_dir", "accept_installs", "backup": {"saved_at", "name"}\|null}` | |
| `discover` | `{}` | `{"hubs": [{"hub_id", "name", "addr", "via": "lan"\|"tailscale"}]}`, xem mục 13 | |
| `init` | `{"models_dir"}` | `{}` | `already_paired`, `disk_full` |
| `check-old` | không | như `adopt`, nhưng chỉ đọc: chạy trước khi hỏi quyền Windows | `config_incompatible` kèm chi tiết |
| `take-over`, `give-back`, `keep` | không | tắt tác vụ cũ, trả lại như trước, hoặc giữ hẳn bản mới | `tasks_denied`, `no_autostart` |
| `adopt` | `{"models_dir"}` | `{"tasks": ["…"]}` | `config_incompatible` kèm chi tiết |
| `pair` | `{"code", "host"?, "models_dir", "replace": false}` | `{"hub": "…"}` | `not_found`, `refused`, `other_hub`, `bad_answer` |
| `check-host` | `{}` | `{"role"}`, gọi trước khi mở NATS, xem mục 18 | |
| `promote` | `{}` | `{"epoch": 2}`, xem mục 18; có thể mất hơn một phút | `no_backup`, `old_host_no_answer`, `not_a_worker`, `disk_full`, `no_nats_server`, `config_incompatible` |
| `set` | `{"models_dir"?, "accept_installs"?, "name"?, "new_id"?: true}` | `{}` | `not_writable` |

Việc nào cũng có thể trả thêm `bad_request` (dữ liệu vào sai) và `error` (lỗi khác); `init` và `adopt` thêm `no_nats_server`; `init`, `adopt` và `pair` thêm `not_writable`; `set` thêm `bad_name`; `pair` trên máy chủ trả `already_paired`.

Dạng chung: `{"ok": true, …}` hoặc `{"ok": false, "reason", "message"}`. Mã ghép đi qua stdin, không nằm trên dòng lệnh. `other_hub` chỉ biết được sau khi đã dùng mã; người dùng đồng ý thì cần mã mới, và màn hình nói rõ điều đó.

Hàm `core.hub_dir()` nhận thêm biến `AI_HUB_DIR` để test và CI chạy hai hồ sơ trên một máy.

### 9. Dựng mới và nhận hub cũ là hai đường khác nhau
`host_setup()` có thể sửa `nats.conf` và tạo lại **cả cặp** chứng chỉ khi thiếu một file, làm mọi máy đã ghép mất kết nối. Vì vậy:

- **`init`** chỉ chạy khi chưa có `nats.conf`. Ghi mọi thứ vào thư mục tạm, kiểm bằng `nats-server -t -c`, rồi mới chuyển vào `~/.nats-lan`. TLS bắt buộc ngay từ đầu.
- **`adopt`** chạy khi đã có `nats.conf`. **Không ghi file nào có sẵn.** Kiểm: `nats-server -t -c` đạt; có đủ `hub-cert.pem` và `hub-key.pem` khớp nhau; `token.txt` nằm trong cấu hình; JetStream bật; cổng 4222. Thiếu gì thì dừng và nêu đúng thứ thiếu. Đạt thì chỉ tạo file **chưa có**: `router-key.txt`, `worker.json`, `host.json`.
- Sau khi `adopt` đạt, vỏ hỏi, ghi lại trạng thái, rồi tắt các tác vụ Windows có hành động trỏ tới `run-gateway.ps1`, `run-registry.ps1`, `run-worker.ps1` hoặc `nats-server`. Trạng thái trước đó nằm ở `~/.nats-lan/old-tasks.json`. Tắt xong thì chờ các cổng trống tối đa 15 giây rồi mới chạy hub mới. Hub mới không sẵn sàng trong 60 giây thì vỏ dừng hết tiến trình của nó, chờ cổng trống, rồi bật lại các tác vụ đúng như cũ. Không xoá tác vụ nào.
- Worker cũ chạy với danh sách adapter riêng (`-Adapters`): `adopt` đọc danh sách đó từ tác vụ và ghi vào `worker.json`, để máy phục vụ đúng các model như trước.

**File trong `~/.nats-lan`** (Mac cùng chỗ):

| File | Ai tạo | Ghi chú |
|---|---|---|
| `nats.conf`, `tls.conf`, `token.txt`, `hub-cert.pem`, `hub-key.pem`, `hub.json` | `init`, `pair` | như hiện nay |
| `router-key.txt` | `init`, `adopt`, `pair` | key của hub, 32 byte ngẫu nhiên; máy tham gia nhận nó lúc ghép |
| `worker.json` | lần chạy worker đầu | `{"v":1,"machine_id":"<32 hex>","name":"PC-A","models_dir":"…","accept_installs":true,"adapters":null}` |
| `host.json` | `init`, `adopt`, `promote` | số lần thay máy chủ, mục 18 |
| `host-backup.json` | worker trên máy tham gia | bản sao để thay máy chủ, mục 18; có token và khoá riêng nên khoá quyền như `token.txt` |
| `jetstream/`, `logs/`, `tools/` | tự tạo | |

Quyền file: Windows khoá thư mục như hiện nay; khoá không được thì ghi cảnh báo vào nhật ký và vẫn chạy. Mac: thư mục `0700`, file bí mật tạo sẵn với `0600` trước khi ghi nội dung.

### 10. Vào từ đâu cũng được: một key, một link
Hub chạy trong LAN hoặc Tailscale, không đưa ra Internet. Chủ sản phẩm chọn dễ dùng hơn là khoá chặt (2026-12-26). Luật chung: **giữ thứ chống nhầm máy, bỏ thứ chỉ chống kẻ trộm mà làm khó người dùng.**

- **Một key** (`router-key.txt`, key phần mềm đang dùng) làm được mọi việc, kể cả cài, gỡ, chuyển model và mời máy. Không có key quản trị. Không phân biệt máy chủ với máy khác.
- **Link đăng nhập:** `http://<địa chỉ>:8131/#key=<key>`. Trang ghi key vào `localStorage` rồi xoá nó khỏi thanh địa chỉ bằng `history.replaceState`. Phần sau `#` không được trình duyệt gửi đi, nên không vào nhật ký. Mở link một lần, thiết bị đó vào thẳng từ lần sau. Key trong link luôn thắng key cũ đã lưu.
- Thẻ **"Mở từ máy khác"** trên trang: link và mã QR cho từng địa chỉ ở mục 13. Máy đã ghép không cần link: lúc ghép nó đã nhận key.
- Vẫn cần key vì nó không tốn gì của người dùng, mà chặn được hai chuyện vô tình: khách trong Wi-Fi mở nhầm trang, và một trang web bất kỳ trên trình duyệt gọi vào hub. Key nằm trong header, router không dùng cookie và không trả `Access-Control-*`, nên không cần kiểm thêm `Host` hay `Origin`.
- Router từ chối (403 `not_local_network`) địa chỉ nguồn ngoài loopback, `10/8`, `172.16/12`, `192.168/16` và `100.64/10` (Tailscale). Đây là chốt cho trường hợp ai đó lỡ mở cổng trên modem. Đường hầm công khai như Tailscale Funnel đi vào qua loopback nên chốt này **không** chặn được; README nói rõ đừng bật.

Đã cân nhắc: hai key và chỉ cho quản trị tại máy chủ (bản spec trước). Bỏ: người dùng phải đi tới máy chủ cho mọi việc. Không cần key nào: bỏ, vì đổi lại chỉ bớt được một lần mở link.

Thứ chống nhầm nằm ở mục 12.

### 11. API thêm trong đợt này

`GET /v1/hub`, đường duy nhất không cần key ngoài trang và tài liệu: `{"hub_id", "name", "version", "epoch", "host_id"}`. Chỉ để tìm và nhận ra hub.

`GET /v1/machines`:
```json
{"machines": [{"id": "3f…", "name": "PC-A", "os": "windows", "online": true, "age": 3.1, "version": "1.0.0",
  "gpu": {"name": "NVIDIA GeForce RTX 4080", "type": "cuda", "total_mb": 16376, "free_mb": 4100},
  "ram_mb": 32600, "disk_free_mb": 210000, "accept_installs": true, "via": "lan", "duplicate_id": false}]}
```
`gpu` là `null` khi máy không có GPU dùng được. `via` là đường máy đó đang nối tới hub: `lan` hoặc `tailscale`. `/health` và `/v1/models` giữ nguyên trường cũ; test hiện có khoá chúng.

`PATCH /v1/admin/machines/{id}` `{"name"?, "accept_installs"?}` → 200 với đối tượng máy. Router hỏi thẳng máy đó ở `ai.machine.<machine_id>.set`, máy tự ghi `worker.json` rồi mới trả lời. Lỗi: 404 `no_such_machine`, 503 `machine_offline`, 409 `duplicate_machine`, 422 `bad_name` (rỗng, quá 40 ký tự, có ký tự điều khiển).

Mọi câu trả lời của router có header `X-AI-Hub: <hub_id>`. Câu trả lời do một máy trong hub tạo ra có thêm `X-AI-Machine: <machine_id>`; kết quả job có thêm trường `machine_id` cạnh `machine`.

`/v1/admin/invite`, gọi được từ mọi máy:

| Lệnh | Trả về |
|---|---|
| `POST` | 201 `{"code", "expires_at", "addrs", "command", "status": "waiting"}`; `addrs` là các địa chỉ ở mục 13. Đang có mã còn sống thì trả lại chính mã đó |
| `GET` | 200 như trên, `status` là `waiting`, `paired` (kèm `peer`), `expired`, `exhausted`, `cancelled`; chưa từng mời thì 404 `no_invite`. `code` chỉ có khi `waiting` |
| `DELETE` | 204, đóng cổng 8132 |

Lỗi: 409 `pair_port_in_use`, 409 `not_host` khi máy này không phải hoặc không còn là máy chủ, 503 `no_lan_address`, 503 `lan_disabled` khi hub đang chỉ nghe loopback (mục 13): không mở cổng, không tạo mã. Riêng `--headless` được mời qua loopback với cổng riêng để CI ghép thử: vỏ đặt `AI_HUB_HEADLESS_PAIR_PORT` cho router, và không bao giờ đặt nó khi có cửa sổ. Mọi câu trả lời có `Cache-Control: no-store`. Cổng 8132 nghe trên mọi card mạng, để máy ở xa ghép được qua Tailscale. Đóng cửa sổ không huỷ mã. Dùng lại `Invite` và `open_invite` có sẵn.

Thẻ "Dùng từ phần mềm khác" lấy key ngay từ trình duyệt, vì trang đã đăng nhập bằng chính key đó. Không có API trả key.

**Dạng lỗi chung** của các đường mới: `{"error": {"message", "type": "router_error", "code": <số HTTP>, "reason": "<mã>", "details": {}}}`. Ba trường đầu như hiện nay.

`/v1/models` thêm trường cấp ngoài `"not_installed": ["9router", "muse-studio"]`; `sources` giữ nguyên hai giá trị `ready` và `offline`. Một nguồn nằm trong `not_installed` khi chưa bao giờ trả lời router này (ghi nhớ ở `~/.nats-lan/seen-sources.json`). Nhận hub cũ thì ghi sẵn là đã thấy. D3 không có worker nào thì đơn giản là không hiện.

### 12. Không nhầm máy, không nhầm hub
Bỏ bớt khoá thì phần này phải chặt. Mỗi kiểu nhầm có một chốt, và chốt nào cũng tự chạy:

| Nhầm kiểu gì | Chốt |
|---|---|
| Nối nhầm hub (hai hub trong nhà, IP bị cấp cho máy khác) | `hub_id` = 16 ký tự hex đầu của SHA-256 chứng chỉ hub. Máy đã ghép chỉ gửi token tới nơi có đúng chứng chỉ đó, dù nối bằng địa chỉ nào (`_PinnedClient` hiện có) |
| Hai máy trùng tên | Mọi thứ đi theo `machine_id`. Tên chỉ để đọc. Trùng tên thì trang ghi thêm 4 ký tự cuối của mã |
| Đổi tên máy | `machine_id` không đổi, model vẫn ở đó |
| Chép ổ đĩa hoặc thư mục `~/.nats-lan` sang máy khác, thành hai máy một mã | Mỗi lần chạy, worker tạo `run_id` ngẫu nhiên và gửi kèm nhịp báo. Registry thấy một `run_id` **quay lại** sau khi đã có `run_id` khác thì đó là hai máy (khởi động lại chỉ đi một chiều). Cả hai bị đánh dấu `duplicate_id`, hub không cài thêm vào mã đó, và trang chỉ chỗ bấm "Đây là máy khác" trong "Máy này" để tạo mã mới |
| Hai máy trỏ chung một thư mục model trên ổ mạng | Thư mục của mỗi model mang mã máy; máy chỉ xoá thư mục của chính nó (đợt 2, mục 2 và 6) |
| Máy chuyển từ hub A sang hub B | Lệnh và thư mục model đều ghi `hub_id`. Hub B không bao giờ xoá hay dùng thư mục của hub A |
| Lệnh cũ, việc cũ rơi vào model mới cùng tên | `install_id` và `rev` (đợt 2, mục 2 và 9) |
| Hai người cùng quản lý từ hai máy, một trang đã cũ | Lệnh thay đổi phải nêu `rev` đang nhìn thấy; lệch thì 409 `changed` và trang tải lại (đợt 2, mục 13) |
| Bấm nhầm | Hộp xác nhận gỡ và chuyển luôn nêu đủ tên model, tên máy và dung lượng. Router ghi một dòng nhật ký: giờ, việc gì, từ địa chỉ nào |
| Hai máy chủ cho cùng một hub, sau khi thay máy | Cặp (`epoch`, `host_id`) lớn hơn thắng; máy kia tự dừng khi thấy (mục 18) |
| Không biết đang xem hub nào | Tên hub (mặc định là tên máy chủ) nằm trên tiêu đề trang và cửa sổ |
| Không biết máy nào đã trả lời | `X-AI-Machine` và `machine_id` (mục 11) |

**Nhịp báo của máy.** Worker gửi `ai.registry.machine` mỗi 10 giây, kể cả khi không có model: `{"v":1, "id", "run_id", "name", "os", "version", "gpu", "ram_mb", "disk_free_mb", "accept_installs", "via", "features": []}`. Registry nhớ theo `id`, trả lời ở `ai.registry.machines`, tính tuổi theo giờ nhận và coi là offline sau 30 giây như hiện nay. Nhịp báo model cũ (`ai.registry.announce`) thêm trường `machine_id`; có trường này thì registry nhớ theo nó thay cho tên máy, vì hiện nay hai máy trùng tên ghi đè lên nhau.

`features` cho router biết worker làm được gì; đợt 2 thêm `install-v1`. Worker bản cũ không gửi nhịp này nên không bao giờ được chọn để cài.

`machine_id` là 32 ký tự hex ngẫu nhiên, tạo một lần. Tên có thể có dấu, có khoảng trắng hoặc trùng nhau, và NATS không nhận những ký tự đó trong khoá.

Cách đo:
- **NVIDIA:** `nvidia-smi --query-gpu=name,memory.total,memory.free,driver_version,compute_cap`. Chỉ dùng GPU đầu tiên như hiện nay; tiến trình model chạy với `CUDA_DEVICE_ORDER=PCI_BUS_ID` và `CUDA_VISIBLE_DEVICES=0` để cùng nói về một card.
- **Mac:** `sysctl iogpu.wired_limit_mb`; bằng 0 thì ước tính 2/3 RAM. Khi đã có `llama-server` (đợt 2) thì lấy số từ `llama-server --list-devices`. Phần trống là số nhỏ hơn giữa tổng đó và RAM còn dùng được. **(chưa thử trên Mac thật, task 5.5)**

### 13. Mạng: LAN, Tailscale và quyền của hệ điều hành
**Địa chỉ của hub.** `core.addresses()` trả danh sách: IP LAN (`lan_ip()` hiện có), và nếu có Tailscale thì IP cùng tên MagicDNS lấy từ `tailscale status --json` (`Self`). Tìm lệnh `tailscale` trong `PATH`, `C:\Program Files\Tailscale\` và `/Applications/Tailscale.app/Contents/MacOS/Tailscale`. Không có Tailscale thì chỉ có LAN, không báo lỗi. Hub không cài, không cấu hình và không đăng nhập Tailscale thay người dùng.

**Tìm hub lúc ghép.** `discover` hỏi cùng lúc: mDNS trong LAN (hiện có), và `GET /v1/hub` ở cổng 8131 của từng máy đang online trong tailnet, mỗi máy 2 giây. Phải có đường thứ hai vì tên `.local` không đi qua Tailscale. Gộp theo `hub_id`. Một hub thì điền sẵn; nhiều hub thì người dùng chọn theo tên; không thấy thì gõ địa chỉ.

**Nối lại từ bất cứ đâu.** `hub.json` thêm `hub_id` và `addrs`, giữ nguyên `url` và `ip` cho bản cũ. Worker thử lần lượt: địa chỉ chạy được gần nhất, các địa chỉ đã nhớ, rồi mDNS, rồi `discover` (mục 18); mỗi địa chỉ 3 giây. Địa chỉ nào không có đúng chứng chỉ thì bỏ qua trước khi gửi token. Nối xong và sau đó mỗi 10 phút, worker hỏi `ai.registry.hub` để lấy danh sách địa chỉ mới; hub bản cũ không trả lời thì giữ danh sách đang có. Nhờ vậy laptop mang ra khỏi nhà tự chuyển sang Tailscale, về nhà vẫn chạy.

**Tên trong link.** `base_url` hiện chỉ nhận tên ngắn của máy, nên gọi bằng tên MagicDNS đầy đủ thì link ảnh, video bị đổi sang IP. Thêm tên này vào danh sách nhận.

**Tốc độ.** Tailscale nối thẳng thì gần bằng mạng thật; phải đi vòng qua máy trung gian (DERP) thì chậm. Mức thời gian trong `hub-speed` chỉ áp cho LAN.

**Windows, chỉ máy chủ.** Trước khi mở cổng nào, ứng dụng giải thích rồi chạy lại chính nó với `--firewall add` để xin quyền một lần. Phải làm trước, vì nếu để Windows tự hỏi, người dùng thường sẽ sinh ra luật **chặn**, và luật chặn thắng luật cho phép. Bước này xoá luật chặn của `python.exe` và `nats-server.exe` trong gói, rồi thêm nhóm luật "AI Hub": TCP 4222 cho `nats-server.exe`; TCP 8131, 8132 và UDP 5353 cho `python.exe`; chỉ nhận từ `LocalSubnet` và `100.64.0.0/10`, mọi loại mạng. Phải ghi rõ dải thứ hai vì card Tailscale có mặt nạ `/32`, nên `LocalSubnet` không gồm máy khác trong tailnet. (Trên máy đã xem, Tailscale tự thêm luật cho phép, nhưng chỉ cho mạng Private và Domain.) Đường dẫn chương trình không đổi khi cập nhật nên không phải hỏi lại.

**Bị từ chối:** ứng dụng chạy với `{bind}` = `127.0.0.1`, thêm `-a 127.0.0.1` cho `nats-server`, đặt `AI_HUB_LAN=0` để registry không phát mDNS và router không mời máy. Hub vẫn dùng được trên máy này; khay và Tổng quan nói "Máy khác chưa vào được" kèm nút cấp quyền lại.

**Máy tham gia** không mở cổng nào nên không hỏi gì.

**Mac:** khai `NSLocalNetworkUsageDescription`. Ứng dụng giải thích trước, rồi thử lại ở giây thứ 1, 3, 10 vì lần đầu có thể bị từ chối trước khi người dùng kịp bấm. Hệ thống **không** cho biết quyền có bị từ chối hay không, nên khi không thấy hub, màn hình nêu cả hai khả năng: chưa cấp quyền, hoặc hub không chạy. mDNS đặt thêm `SO_REUSEPORT` để chung cổng 5353 với macOS **(chưa thử, task 2.4)**.

**Ngủ, thức, đổi mạng:** NATS tự nối lại theo thứ tự địa chỉ ở trên; registry đã tự mở lại socket mỗi 30 giây.

### 14. Khay hệ thống
Ba dạng, khác nhau cả hình lẫn màu:

| Dạng | Khi nào |
|---|---|
| Chạy tốt | mọi tiến trình sẵn sàng |
| Cần chú ý | có tiến trình không sẵn sàng quá 15 giây, mất kết nối hub quá 30 giây, hoặc LAN chưa mở |
| Đã dừng | vỏ còn chạy nhưng hub đã dừng (đang khởi động lại, hoặc lỗi không tự sửa được) |

Thực đơn: dòng trạng thái, Mở AI Hub, Mời máy (chỉ máy chủ; mở trang ở `/#moi`), Máy này, Khởi động lại, Chạy cùng máy tính, Mở thư mục nhật ký, Có bản mới (chỉ khi có), Thoát. Trên máy tham gia, "Mở AI Hub" mở trang của hub bằng trình duyệt qua link đăng nhập, nên cũng không phải gõ key.

### 15. Cập nhật, gỡ, ký
- **Cập nhật:** mỗi ngày một lần đọc `release.json` trên nhánh chính của repo; có bản mới thì thực đơn hiện mục mở trang tải. Không gửi gì về máy hay người dùng. Bộ cài mới dừng ứng dụng đang chạy (cùng đường "Thoát"), chờ cây tiến trình hết rồi mới thay file. Tự cập nhật để sau.
- **Gỡ, Windows:** hook của NSIS chạy ứng dụng với `--uninstall`: dừng hub, bỏ tự chạy, xoá luật tường lửa (Windows hỏi quyền thêm một lần), rồi nêu nơi để dữ liệu còn lại. **Mac:** thực đơn "Máy này" có "Chuẩn bị gỡ" làm cùng việc, trước khi kéo ứng dụng vào Thùng rác.
- **Ký:** bản đầu chưa ký bằng chứng chỉ trả tiền. Bản Mac ký ad-hoc. Trang tải ghi các bước qua cảnh báo và mã SHA-256. Mac ký ad-hoc có thể bị hỏi lại quyền sau mỗi lần cập nhật.
- **`release.json`** trong repo: `{"version", "windows": {"url", "sha256"}, "macos": {"url", "sha256"}}`, được sửa bằng một commit ở mỗi lần phát hành. `setup.bat` và `setup.command` chỉ tải đúng bản ghi trong file nằm cạnh chúng. Không lấy mã băm từ chỗ đặt file cài: ai thay được file cài ở đó cũng thay được mã băm.

### 16. Gói gửi cho máy khác khi không có Git
An toàn hiện nay dựa vào `git ls-files`. Bước build tạo `bundle-manifest.json` gồm đường dẫn và SHA-256 của từng file trong `BUNDLE`. Có manifest thì `bundle()` chỉ gói file có trong đó và đúng mã băm; lệch thì dừng và nêu tên. Không có manifest thì dùng Git như cũ. `join.ps1` lấy `uv.exe` từ máy chủ (kèm mã băm trong script) thay cho Python và winget.

### 17. Chế độ không cần bấm
Ứng dụng đã cài nhận `--headless --role host|worker --state-dir <thư mục> --port-base <n>`: cùng bộ giữ tiến trình, không cửa sổ, không khay, không hỏi quyền, chỉ nghe loopback. Mã ghép đưa qua stdin. Nhờ vậy CI chạy được máy chủ và máy tham gia trên cùng một máy.

### 18. Thay máy chủ
Máy chủ tắt thì có người bật lại, nên không có máy dự phòng tự thay. Mục này cho trường hợp máy chủ hỏng hẳn, hoặc muốn đổi sang máy khác.

**Số lần thay.** `~/.nats-lan/host.json` trên máy chủ: `{"v":1, "epoch": 1, "host_id": "<machine_id của máy chủ>", "retired": false}`. `init` và `adopt` tạo với `epoch` 1. So hai máy chủ cùng `hub_id` thì cặp (`epoch`, `host_id`) lớn hơn thắng; phần thứ hai chỉ để phân xử khi hai máy cùng được bấm thay. `GET /v1/hub` và `ai.registry.hub` trả thêm `epoch` và `host_id`. Bản hub cũ không có hai trường này thì tính là `epoch` 0.

**Bản sao.** Registry trả lời `ai.hub.backup` bằng `{"v":1, "hub_id", "epoch", "host_id", "rev", "saved_at", "name", "token", "cert", "key", "api_key", "hf_token", "models", "seen_sources"}`. Đây là **giá trị**, không phải file: `nats.conf` và `tls.conf` chứa đường dẫn của máy cũ nên máy mới tự tạo lại. `rev` là mã băm của nội dung, không tính `saved_at`.
- Registry xem các file nguồn mỗi 5 giây; `rev` đổi thì phát `ai.hub.backup.changed` (chỉ có `rev`). Worker nhận tin thì hỏi bản mới. Worker cũng hỏi lúc nối được hub và mỗi 10 phút, phòng khi lỡ tin.
- Worker kiểm `hub_id` và cặp khoá khớp nhau, rồi ghi `~/.nats-lan/host-backup.json` bằng cách thay file một lần, cùng quyền file với token. `epoch` thấp hơn bản đang giữ thì bỏ qua.
- Phần của đợt 2 (`hf_token`, `models`) là `null` cho tới khi có. Bản sao lớn hơn 900 KB thì registry ghi cảnh báo và không gửi, vì NATS giới hạn 1 MiB.
- Registry không gửi bản sao có token khác token lúc nó khởi động; phải khởi động lại NATS và registry trước. Người ta đổi token để loại một máy, và máy đó lúc này vẫn còn nối.
- Worker chạy trên chính máy chủ không giữ bản sao.

**Thay.** Màn hình "Máy này" trên máy tham gia có nút "Biến máy này thành máy chủ". Hộp xác nhận nêu bản sao có từ lúc nào, và những gì không mang theo được. Vỏ kiểm cổng, xin quyền tường lửa như máy chủ mới, rồi gọi `python -m hub app promote`:
1. Dựng và kiểm cấu hình mới trong thư mục tạm trước, để cấu hình hỏng thì máy cũ chưa phải dừng.
2. Nối thử máy chủ cũ. Nối được thì lấy bản sao mới nhất, rồi gửi `ai.hub.retire` kèm `epoch` và `host_id` mới. Máy cũ ghi `retired: true` xong mới trả lời, rồi dừng. Nối được mà nó không trả lời trong 10 giây, thì dừng với `old_host_no_answer` và không đổi gì. Người dùng tắt máy đó rồi bấm lại. Máy cũ nhận lời thì chờ NATS của nó tắt hẳn, tối đa 40 giây. Trước khi ghi `retired: true`, máy cũ tự ghi `host-backup.json` để sau này được thay trở lại.
3. Không nối được thì dùng bản sao trên đĩa. Không có bản sao thì `no_backup`.
4. Chuyển phần đã dựng vào chỗ thật. Dựng như `init` (`nats-server -t`), nhưng dùng lại chứng chỉ, token và key trong bản sao. `epoch` là số lớn nhất từng thấy (bản sao, `hub.json`, `host.json`, máy đang chạy) cộng một, tối thiểu 2; `host_id` là máy này. `worker.json` giữ nguyên nên model trên máy này vẫn dùng được.
5. `hub.json` trỏ về chính máy này. File bị thay còn bản `.bak`.

Bước 2 xong mà bước 4 hỏng thì máy cũ đã dừng: màn hình nói rõ, và mở lại máy cũ bằng chính nút này trên máy cũ.

**Các máy khác tìm sang.** `hub.json` thêm `epoch` và `host_id` lớn nhất từng thấy. Nối xong, worker hỏi `ai.registry.hub`: thấp hơn mức đã nhớ thì ngắt, bỏ qua địa chỉ đó và thử tiếp; cao hơn thì ghi nhớ. Hết địa chỉ đã nhớ và mDNS thì worker chạy `discover` (mục 13), lọc theo `hub_id`, lấy máy chủ có cặp số lớn nhất. Worker chuyển sang máy chủ khác thì thoát mã 79 để đăng ký lại hàng đợi. Bước này cần cho máy ở xa, vì địa chỉ Tailscale của máy chủ mới là địa chỉ lạ.

**Máy chủ cũ quay lại.** Trước khi mở NATS, và mỗi 60 giây khi đang chạy, máy chủ chạy `discover`. Trước khi mở NATS, vỏ gọi `app check-host`. Thấy cùng `hub_id` với cặp số lớn hơn thì nó nối thử bằng đúng chứng chỉ và chỉ tin khi `ai.registry.hub` ở đó xác nhận, vì ai trong mạng cũng khai được một số lớn. Đúng thì nó ghi `retired: true`, registry thoát với mã 79 để vỏ dừng NATS, router và worker (mục 4), và máy chạy tiếp như một **máy tham gia**: chứng chỉ và token vẫn đúng nên không phải ghép lại, và model trên máy đó dùng lại được. Khay báo "PC-A đang là máy chủ". `app status` trả `role: "worker"` khi `retired` là `true`. `hub.json` của nó được ghi lại thành `ai-hub.local` kèm địa chỉ máy mới; `host.json` là chỗ duy nhất quyết định vai trò.

**Hub chạy bằng tác vụ Windows cũ** (không có ứng dụng): không gì dừng được NATS, nên registry từ chối `ai.hub.retire` và máy bấm thay nhận `old_host_no_answer`. Người dùng tắt các tác vụ đó trước. Nó tự thấy máy chủ mới hơn thì registry thôi chạy nhưng NATS và router vẫn còn, và máy đang nối vào đó không tự chuyển đi: cũng phải tắt các tác vụ này.

**Giới hạn, nói rõ trên màn hình và trong README:**
- Hai máy chủ không thấy nhau (mạng bị tách) thì cùng chạy cho tới khi thấy nhau. Sau đó máy có số nhỏ dừng. Việc đang chờ ở máy đó mất.
- Hàng đợi, kết quả job chưa lấy và model nằm trên máy hỏng không có trong bản sao.
- Phần mềm gọi bằng IP hoặc tên Tailscale của máy cũ phải đổi địa chỉ. `ai-hub.local` trong LAN thì không.
- Mạng không dùng được tên `.local` và không có Tailscale thì các máy khác không tự tìm ra máy chủ mới; phải ghép lại.
- Thay đổi cấu hình làm ở bên thua trong lúc mạng bị tách thì mất. Máy được thay trở lại làm máy chủ vẫn còn hàng đợi cũ của nó.
- Bản sao có từ trước một lần đổi token thì không dùng được với các máy đã ghép lại sau đó; hộp xác nhận nêu ngày của bản sao vì lý do này.

Đã cân nhắc: xuất file bằng tay (bỏ, lúc ổ đĩa hỏng thì thường chưa ai xuất) và máy dự phòng tự thay (bỏ, cần ít nhất ba máy luôn bật để không sinh ra hai máy chủ).

## Risks / Trade-offs

- [Ứng dụng sập thì hub dừng] → phần Rust không chạy code của model hay của trang; tự mở lại khi đăng nhập; test cố ý giết từng tiến trình.
- [Phần mềm diệt virus chặn ứng dụng chưa ký] → mã nguồn và bước build công khai, có SHA-256; ghi cách xử lý.
- [Chưa có máy Mac thật] → CI kiểm được cài, chạy, ghép và API. Khay, quyền mạng và GPU phải thử trên máy thật.
- [Hub chỉ chạy sau khi người dùng đăng nhập Windows] → chấp nhận; ghi trong README. Dịch vụ hệ thống cần quyền quản trị và để sau.
- [Ai có key thì làm được mọi việc, và key đi HTTP rõ trong LAN] → chấp nhận theo lựa chọn của chủ sản phẩm. Qua Tailscale thì đường truyền đã được mã hoá. README ghi: ở Wi-Fi công cộng chỉ dùng qua Tailscale. Lộ key thì tạo key mới và ghép lại phần mềm.
- [Máy tham gia chỉ gửi key tới địa chỉ vừa đưa ra được chứng chỉ của hub. Kẻ đứng giữa trong LAN chuyển tiếp cổng NATS tới hub thật vẫn qua được bước này] → chấp nhận cùng lý do trên; bịt hẳn cần HTTPS cho router.
- [Phần mềm đang giữ key ra lệnh nhầm vào đường quản trị] → các đường này tách riêng dưới `/v1/admin/`, thay đổi phải nêu `rev`, nên không gọi trúng do vô tình.
- [Tailscale đổi dạng `status --json`] → chỉ đọc bốn trường (`Self.DNSName`, `Self.TailscaleIPs`, `Peer.*.TailscaleIPs`, `Peer.*.Online`); đọc hỏng thì coi như không có, gõ địa chỉ vẫn được.
- [Mọi máy đã ghép dùng chung một token NATS, nên đọc được việc và giả được nhịp báo của nhau] → chấp nhận: máy đã ghép là máy được tin. NATS không cho giữ token chung và tách quyền cùng lúc (đã thử), nên tách sẽ buộc ghép lại mọi máy.

- [Máy nào đã ghép cũng giữ khoá riêng của hub trong bản sao, nên đủ để thành máy chủ] → chấp nhận: máy đã ghép là máy được tin. Bán hay mất một máy thì đổi token và ghép lại; muốn chắc hơn thì dựng hub mới.
- [Chép nguyên ổ đĩa của máy chủ sang máy khác rồi bật cả hai thì có hai máy chủ cùng danh tính, không máy nào tự nhường] → giới hạn đã biết: muốn đổi máy chủ thì dùng nút "Thay máy chủ", không chép ổ đĩa.
- [Ứng dụng cài cho riêng người dùng, nên phần mềm độc đã chạy dưới tài khoản đó có thể tráo file chương trình rồi chờ người dùng đồng ý UAC ở bước tường lửa] → chấp nhận, như mọi ứng dụng cài không cần quyền quản trị. Cách thả DLL cạnh file chương trình thì phải bị chặn.

## Migration Plan

Xem mục 9. Quay lại: thoát ứng dụng, bật lại các tác vụ trong `old-tasks.json`.

## Open Questions

Không có câu hỏi nào chặn việc viết code. Các quyết định của chủ sản phẩm nằm ở mục 5 của `KE-HOACH.md`.
