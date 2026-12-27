# AI Hub

Biến các máy tính trong nhà hoặc văn phòng thành một hệ thống AI dùng chung. Mọi phần mềm và mọi máy chỉ cần **một địa chỉ và một key** để chat, tạo ảnh, tạo video, chép lời hay chạy model riêng của bạn.

- **Cài model bằng một link Hugging Face.** Dán link, hub xem máy nào chạy được, tải về, thử, rồi dùng.
- **Nhiều máy, một hub.** Mời thêm máy bằng mã 8 số. Hub chia việc cho máy còn rảnh và xếp hàng công bằng giữa các phần mềm.
- **Google Flow.** Bật một công tắc để tạo ảnh và video bằng tài khoản Google của chính bạn (Windows).
- **Dùng ở xa qua Tailscale.** Hub không mở ra Internet công khai và không gửi thông tin máy của bạn đi đâu.

![Trang Tổng quan: hai máy và các model đang chạy trên từng máy](docs/images/tong-quan.png)

Cách gọi theo chuẩn OpenAI: [`docs/API.md`](docs/API.md), hoặc `http://ai-hub.local:8131/docs` khi hub đang chạy.

> **Chưa có bản phát hành.** Bộ cài cho Windows và Mac đang được thử. Khi có, link tải nằm ở trang [Releases](https://github.com/ngocminh2k/ai-hub/releases). Kế hoạch: [`KE-HOACH.md`](KE-HOACH.md).

## Cài

**Cần gì:** Windows 10 hoặc 11 (64-bit), hoặc Mac chip Apple (macOS 13.3 trở lên). Model chạy nhanh nhất với card NVIDIA. Không cần cài sẵn Python, Docker hay Git.

1. Tải bộ cài ở trang Releases rồi mở. Hoặc tải cả repo về và mở `setup.bat` (Windows) hay `setup.command` (Mac): file này tải đúng bộ cài đã ghi trong `release.json`, kiểm mã băm rồi mới mở.
2. Bộ cài chưa có chữ ký trả tiền, nên hệ điều hành sẽ cảnh báo:
   - **Windows:** bấm **More info**, rồi **Run anyway**.
   - **Mac:** mở **System Settings**, **Privacy & Security**, bấm **Open Anyway**.
3. Máy đầu tiên: chọn **Làm máy chủ mới**. Windows hỏi quyền một lần để mở tường lửa cho mạng nhà.
4. Máy tiếp theo: cài như trên, chọn **Tham gia hub**, gõ mã 8 số hiện ra khi bấm **Mời máy** trên trang của hub.

   ![Hộp Mời thêm máy với mã 8 số](docs/images/moi-may.png)

Hub chạy khi bạn đã đăng nhập vào máy. Đóng cửa sổ thì hub vẫn chạy ở khay hệ thống; muốn tắt hẳn thì chọn **Thoát** ở đó.

## Dùng

- **Mở trang quản lý:** bấm biểu tượng AI Hub ở khay, chọn **Mở AI Hub**.
- **Thêm model:** mục **Model**, dán link Hugging Face. Hiện nhận model chat và embedding dạng GGUF.

  ![Chọn máy để cài model: máy nào vừa, máy nào thiếu bộ nhớ](docs/images/cai-model.png)
- **Google Flow:** mục **Dịch vụ**, bật công tắc rồi làm theo các bước. Flow cần trình duyệt ego lite của Citro Labs; hub hỏi trước khi cài. Google có thể hạn chế tài khoản được dùng tự động, và video tốn credit của bạn.

  ![Mục Dịch vụ với Google Flow đang bật và hai tài khoản dùng được](docs/images/dich-vu.png)
- **Từ phần mềm khác:** địa chỉ `http://ai-hub.local:8131/v1`, key lấy trên trang quản lý.
- **Từ xa:** cài [Tailscale](https://tailscale.com) trên cả hai máy, rồi dùng địa chỉ Tailscale của máy chủ.

## Nên biết

- **Đừng mở cổng của hub ra Internet.** Hub chỉ dành cho mạng nhà và Tailscale.
- Ai có key, hoặc có máy đã tham gia, thì dùng và điều khiển được cả hub. Trong mạng nhà, key đi không mã hoá. Key cũng nằm trong mã QR và link đăng nhập bạn chép; đừng gửi chúng cho người khác.
- **Máy chủ hỏng:** trên một máy tham gia, mở **Máy này** và bấm **Biến máy này thành máy chủ**. Việc đang chờ và model nằm trên máy hỏng không được mang theo. Đừng chép nguyên ổ đĩa sang máy khác.
- **Muse và 9router** chưa đi kèm. Đã tự cài thì hub nhận và dùng.

---

# Vận hành bằng tay

Phần dưới dành cho hub chạy từ mã nguồn bằng tác vụ Windows, không dùng ứng dụng. Tên máy là tên ví dụ: `MAIN_PC` là máy chủ hub, `WORKER-PC` là máy tham gia thêm.

Các dịch vụ hub chuyển tiếp tới mà bạn tự cài: 9router (chat, ảnh, chép lời), [muse-flow2api](https://github.com/ngocminh2k/muse-flow2api) (Muse, và Google Flow khi công tắc trong hub đang tắt; trong tài liệu này gọi là `muse-studio`), model D3. Thiếu dịch vụ nào thì chỉ các model của dịch vụ đó báo `offline`. Model tự dựng: mỗi adapter cần một thư mục trong `models/`, không nằm trong git.

**Kiến trúc**
1. NATS (MAIN_PC, cổng 4222, xác thực bằng token trong `~\.nats-lan\token.txt` hoặc env `AI_HUB_TOKEN_FILE`). Địa chỉ: env `AI_HUB_URL` nếu có; không thì địa chỉ lưu lúc ghép (`~\.nats-lan\hub.json`), qua TLS với chứng chỉ ghim. Không có cả hai thì báo lỗi, không đoán địa chỉ.
2. Mỗi PC chạy 1 worker, khai báo các adapter (mỗi adapter = 1 AI, 1 file trong `adapters/`).
3. Worker nghe `ai.<cap>.run` (queue group = cap, NATS tự chia tải giữa các máy) và trả `{ok, result|error, machine, seconds}`.
4. Worker cũng kéo job từ stream JetStream `AIJOBS` (work queue, consumer bền `<cap>`): job gửi lúc chưa có worker sẽ chờ.
5. Kết quả job hàng đợi ghi vào KV `AIRESULTS` theo job id (giữ 24h); CLI `--queue` đợi key đó.
6. Heartbeat 10s mỗi adapter -> `ai.registry.announce`; registry (chạy trên MAIN_PC) ghi last-seen, quá 30s im = offline.
7. Mặc định mỗi adapter chạy 1 job một lúc (1 GPU); đổi bằng `--concurrency`.
8. VRAM: worker đo GPU đầu tiên bằng `nvidia-smi` và gửi kèm heartbeat; `GET /v1/models` hiện theo từng máy (`machines`). Adapter có `vram_mb` (MB, số đo đỉnh) chỉ được lấy job khi model đã nạp, hoặc VRAM trống >= `vram_mb` + 500 MB. Nhiều máy cùng có một model: máy đã nạp sẵn nhận job trước, rồi tới máy đang dùng ít VRAM hơn (worker chờ 1 tới 4 giây trước khi nạp, càng đầy càng lâu). Thiếu chỗ thì worker nhả model rảnh lâu nhất (`unload()`), mỗi lúc chỉ nạp một model; vẫn thiếu thì job nằm lại hàng đợi cho máy khác. VRAM trống dưới 500 MB (D3 hay phần mềm khác vừa chiếm) thì worker nhả mọi model đang rảnh trong vòng 15 giây. `vram_mb = None`: không chặn, không nhả. `audiobox`, `clap-mood` tự nhả model sau 180 giây rảnh. Đo ngày 2026-12-25: `moss-music` 9200, `muq-eval` 2200, `music2emotion` 1600, `clap-mood` 1200, `audiobox` 900 MB. Lệnh gọi đồng bộ (`ai.<cap>.run`) không qua quy tắc này.
9. Model treo: `moss-music`, `audiobox` hạn 1500s (gồm nạp); `muq-eval`, `clap-mood`, `music2emotion` hạn 900s nạp + 600s chạy. Quá hạn hoặc tiến trình chết thì tắt tiến trình, job báo lỗi, job sau nạp lại.
10. Chỉ LAN. Không lưu/log token hay key.

| Subject | Loại | Nội dung |
|---|---|---|
| `ai.<cap>.run` | request/reply | `{action, payload}` -> `{ok, result\|error, machine, seconds}` |
| `ai.job.<cap>` | JetStream (AIJOBS) | `{id, action, payload}`; kết quả ở KV `AIRESULTS[id]` |
| `ai.registry.announce` | publish | `{machine, capability, state, actions, ts, vram_total_mb, vram_free_mb, device}` (hai số VRAM và `device` có thể null) |
| `ai.registry.list` | request/reply | bảng hiện tại (state: ready/loadable/busy/offline) |

**CPU hay GPU**: `machines[].device` trong `GET /v1/models` là `cuda` hoặc `cpu` theo thiết bị model đã nạp (trống khi chưa nạp hoặc model không báo). Adapter lấy giá trị này từ `serve.py` (`"device"` trong dòng báo sẵn sàng hoặc trong phản hồi). Máy có GPU NVIDIA mà model nạp bằng CPU thì worker ghi một cảnh báo mỗi lần nạp.

**Thêm AI mới**: copy `adapters/_template.py` -> `adapters/<ten>.py`, sửa `capability`, `actions`, `state()`, `run()` (class tên `Adapter`); model tốn VRAM thì thêm `vram_mb` đã đo và `unload()`; đặt `device` theo thiết bị model báo. Chạy worker với `-Adapters <ten>`, hoặc `-Adapters auto` để chạy mọi adapter có model đã cài. Không sửa gì khác.

**Chạy** (thư mục này; venv `.venv`, cài bằng `pip install -r requirements.txt`). Ba script `run-*.ps1` chạy qua `run-loop.ps1`: tiến trình thoát thì 10 giây sau chạy lại, và dừng task thì mọi tiến trình bên trong cũng dừng. Khởi động lại một dịch vụ: `Stop-ScheduledTask <tên>; Start-ScheduledTask <tên>` (`AIHub-Registry`, `AIHub-Gateway`, `AIHub-Worker-Music`).
```
.\run-registry.ps1                                   # 1 lần, trên MAIN_PC
$env:D3_ENV_FILE="C:\path\to\.env"; .\run-worker.ps1 -Machine MAIN_PC -Adapters d3
.\.venv\Scripts\python -m hub list
.\.venv\Scripts\python -m hub run d3 health '{}'
.\.venv\Scripts\python -m hub run d3 systemone '{...}' --queue
.\.venv\Scripts\python -m pytest -q tests            # cần NATS đang chạy, tự skip nếu không
# tests/test_ui_browser.py mở trang trong trình duyệt: cần `pip install playwright; python -m playwright install chromium` ở Python ngoài .venv, thiếu thì tự skip
```

## Địa chỉ của hub

- Phần mềm trong LAN gọi `http://ai-hub.local:8131`. Khi đang chạy, registry trả lời câu hỏi mDNS về tên này bằng địa chỉ LAN (IP đổi thì đổi theo trong 60 giây). Windows thấy thêm địa chỉ IPv6 `fd61:6968:7562::1`: không máy nào dùng địa chỉ đó, nó chỉ giúp Windows tìm ra tên trong khoảng 0,1 giây thay vì 2,7 giây.
- Chính MAIN_PC gọi `http://127.0.0.1:8131`; container Docker trên MAIN_PC gọi `http://host.docker.internal:8131`.
- Dùng IP khi thiết bị hoặc mạng không phân giải được `.local` (nhiều điện thoại, Docker, Wi-Fi chặn multicast). IP do router Wi-Fi cấp nên có thể đổi.
- `MAIN_PC.local` vẫn chạy, nhưng dấu gạch dưới làm một số thư viện từ chối tên máy.
- `http://` không xác minh máy chủ: máy lạ trong LAN giả tên `ai-hub.local` có thể nhận được key router. Phần mềm quan trọng nên dùng IP.
- Tường lửa trên máy chủ (PowerShell quyền admin, chỉ cần khi chưa có luật cho `python.exe`):
```powershell
New-NetFirewallRule -DisplayName "AI Hub (TCP)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 4222,8131,8132 -RemoteAddress LocalSubnet
New-NetFirewallRule -DisplayName "AI Hub (mDNS)" -Direction Inbound -Action Allow -Protocol UDP -LocalPort 5353 -RemoteAddress LocalSubnet
```

## Thêm một máy

Máy mới chỉ cần Windows 10 hoặc 11 và ở cùng mạng LAN. Không cần quyền quản trị, không phải mở cổng nào.

1. Trên MAIN_PC, trong thư mục này, chạy `.\invite.ps1`. Cửa sổ hiện **một dòng lệnh**, dùng được 10 phút, cho một máy.
2. Trên máy mới, mở PowerShell hoặc Command Prompt (cửa sổ thường), dán dòng đó rồi Enter.

Dòng lệnh tự cài Python nếu thiếu, tải code từ MAIN_PC, ghép máy, chạy worker cho các model đã cài, rồi kiểm cổng 4222 và 8131. Cuối cùng nó hiện model của máy trên hub, địa chỉ API và địa chỉ tài liệu. Máy không có model nào vẫn gọi được API.

- **Dòng lệnh giống như mật khẩu.** Ai dán trước thì người đó vào được hub, và mọi máy đã ghép có toàn quyền trên hub. Chỉ gửi cho chính mình, chỉ mời máy của mình. Khi có máy vào, `invite.ps1` hiện IP của máy đó; IP lạ thì đổi token (xem dưới).
- **Đưa luôn key của router cho máy mới:** `.\invite.ps1 -GiveApiKey`. Key nằm trong `~\.nats-lan\router-key.txt` của máy đó.
- **Cập nhật code cho máy đã tham gia:** làm lại đúng hai bước trên. `models\`, `.venv`, các file `.env` và adapter tự viết được giữ; code cũ nằm trong `_backup-<ngày giờ>`. Nên làm khi máy không có job: job bị cắt giữa chừng chỉ chạy lại sau tối đa một giờ.
- **Kiểm lại bất cứ lúc nào** trên máy đó, trong thư mục `ai-hub`: `.\.venv\Scripts\python -m hub check`.
- **Phần mềm diệt virus chặn dòng lệnh:** chép thư mục này (trừ `.venv` và `models`) sang máy mới, chạy `.\pair.ps1`, gõ mã 8 số mà `invite.ps1` cũng hiện (không tìm thấy hub thì thêm `-HubHost <IP của MAIN_PC>`), rồi `.\run-worker.ps1 -Adapters auto`.
- Kết quả ghép nằm trong `~\.nats-lan\` của người dùng Windows đó: `token.txt` (hoặc `AI_HUB_TOKEN_FILE`), `hub-cert.pem`, `hub.json`. `AI_HUB_URL` nếu còn đặt thì vẫn được ưu tiên, và kết nối đó không mã hoá.

## Cấu hình NATS trên máy chủ

Trong thư mục này trên MAIN_PC, lúc không có job nào đang chờ hoặc đang chạy:

```powershell
.\.venv\Scripts\python -m hub host-setup               # một lần: chứng chỉ, tls.conf, hub.json; vẫn nhận máy cũ không mã hoá
.\.venv\Scripts\python -m hub host-setup --tls-only    # khi mọi máy đã ghép: từ chối kết nối không mã hoá
.\.venv\Scripts\python -m hub host-setup --new-token   # đổi token, để loại một máy
nats-server -t -c $env:USERPROFILE\.nats-lan\nats.conf  # kiểm trước khi khởi động lại
```

- Sau mỗi lệnh `host-setup`: khởi động lại `NATS-LAN`, rồi ba dịch vụ của máy chủ.
- Sau `--new-token`: mọi máy khác phải tham gia lại bằng dòng lệnh mới.
- Trước `--tls-only`: mọi kết nối trong `http://127.0.0.1:8222/connz` phải có `tls_version`, nếu không máy đó sẽ mất kết nối mà không báo gì.
- Mở lại cho máy cũ: chép `tls.conf.bak` đè lên `tls.conf`, khởi động lại NATS.
- `hub-key.pem` không chép đi đâu. Tạo lại chứng chỉ thì mọi máy phải tham gia lại.

## Router (một địa chỉ, một key)

`gateway/router.py` nghe `http://ai-hub.local:8131` (task `AIHub-Gateway`, `run-gateway.ps1`). Cách gọi, các trường, giới hạn và mã lỗi: [`docs/API.md`](docs/API.md). `/` là trang quản lý (`gateway/ui/`, không cần key, sửa file là có hiệu lực ngay). Router trả chính file đó ở `/docs`, `/docs.md`, `/llms.txt` và bản cho máy đọc ở `/openapi.json`; sửa file là có hiệu lực ngay. Thêm một đường dẫn vào router mà không ghi vào hai file này thì test hỏng.

**Key**: file `~\.nats-lan\router-key.txt` (một chuỗi ngẫu nhiên, không commit). Thiếu file hoặc file rỗng thì router không khởi động, và `run-gateway.ps1` chạy gateway D3 cũ thay thế (chỉ có `/v1/systemone`, `/health`). Tạo file key một lần:
```powershell
python -c "import secrets,pathlib; (pathlib.Path.home()/'.nats-lan'/'router-key.txt').write_text(secrets.token_urlsafe(32))"
```

| Đường dẫn | Đích |
|---|---|
| `POST /v1/chat/completions`, `/v1/responses`, `/v1/messages`, `/v1/images/generations` | model đã cài trên hub tới máy đang giữ nó; `flow-*` do router tự làm khi Google Flow đang bật; `muse-*` (và `flow-*` khi tắt) tới muse-studio; còn lại tới 9router |
| `/v1/images/edits`, `/v1/images/tasks`, `/v1/videos`, `/v1/media/{tên}` | muse-studio |
| `/v1/audio/transcriptions`, `/v1/audio/speech`, `/v1/embeddings` | 9router |
| `/v1/systemone`, `/health` | D3 và registry, qua hub |
| `/v1/files`, `/v1/jobs` | model chạy trên hub |
| `/v1/models` | router tự gộp từ ba nguồn |

- Lỗi 401 luôn là sai key router; 401 từ dịch vụ phía sau thành 502 kèm tên dịch vụ. `ready` của 9router chỉ nghĩa là có trong danh sách.
- Link `/v1/media/...` trong phản hồi được đổi theo địa chỉ client vừa gọi, kể cả link đã lưu trong tác vụ; không đặt địa chỉ trong `muse-studio\.env`. `Host` chỉ được dùng khi là tên của máy chủ (`ai-hub.local`, tên máy, `<tên máy>.local`, `localhost`, `host.docker.internal`, IP của kết nối) hoặc nằm trong `AI_ROUTER_HOSTS` (ngăn bằng dấu phẩy); còn lại dùng IP và cổng của kết nối.
- Worker chết giữa chừng thì hub chỉ phát lại job sau 3600 giây; trong lúc đó client vẫn thấy `queued`.
- Env: `AI_ROUTER_HOSTS`, `AI_ROUTER_KEY_FILE`, `AI_ROUTER_MUSE_ENV` (mặc định `~\muse-studio\.env`, đọc lại mỗi yêu cầu), `AI_ROUTER_9ROUTER_URL` (`http://127.0.0.1:20128`), `AI_ROUTER_MUSE_URL` (`http://127.0.0.1:18610`), `AI_ROUTER_TIMEOUT` (900), và `AI_GATEWAY_HOST`/`PORT`/`TIMEOUT` như dưới.
- Quay lại như cũ: cho `run-gateway.ps1` chạy `gateway\d3_gateway.py`.

## Gateway D3 (HTTP -> hub)

App gọi `POST {d3Url}/v1/systemone` như cũ; `gateway/d3_gateway.py` (router kế thừa nó) nhận và chuyển sang hub (capability `d3`, action `systemone`). Chạy trên MAIN_PC bằng task `AIHub-Gateway` (lúc đăng nhập, `run-gateway.ps1`), nghe `0.0.0.0:8131`. NATS tắt thì `/v1/systemone` và `/health` trả 503 trong 6 giây.

**(a) Máy nào chạy gì**

| Máy | Capability |
|---|---|
| MAIN_PC | moss-music, music2emotion, muq-eval, audiobox, clap-mood |
| WORKER-PC | d3; và muq-eval, audiobox, clap-mood để đỡ việc khi còn chỗ |
| (theo yêu cầu, không tự chạy) | qwen-omni |

`GET /health` trả bảng registry (machine, capability, state, age, vram_total_mb, vram_free_mb, device) để xem máy nào đang phục vụ gì.

**(b) Quy tắc đi ra ngoài**: hub chỉ nghe trong LAN và Tailscale. Hub chỉ tự gọi ra Internet khi cài model (Hugging Face, GitHub cho llama.cpp), khi tải công cụ đi kèm (GitHub), khi ứng dụng hỏi có bản mới không (`release.json` trên GitHub), và khi bạn bật Google Flow. D3 không bao giờ tự chuyển ra ngoài. Quyết định fallback sang model cloud ("jev") nằm trong app (`core.decision_routes`: `data_residency` = `local_only_pii` hay `public_cloud_ok`). Gateway chỉ trả lỗi khi D3 không dùng được: 503 (không có worker d3 / hub không tới được / quá 30 s không heartbeat, trả ngay, không chờ), 504 (quá `AI_GATEWAY_TIMEOUT`, mặc định 900 s), 422 (D3 từ chối, kèm lý do), 401 (sai key). App tự chuyển 503/504 sang cloud theo luật của nó.

**(c) Trỏ app vào gateway**: đặt setting `d3Url` của app = `http://127.0.0.1:8131`. Ảnh/video quá ~12 MB tự đi qua Object Store `AIFILES` và được xoá sau job.

Env: `AI_GATEWAY_HOST` (127.0.0.1), `AI_GATEWAY_PORT` (8131), `AI_GATEWAY_KEY` (nếu đặt, bắt buộc `Authorization: Bearer <key>`), `AI_GATEWAY_TIMEOUT`, `AI_GATEWAY_INLINE_MAX`.
