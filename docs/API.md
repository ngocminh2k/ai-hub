# API của AI Hub

Một địa chỉ trong mạng LAN cho mọi loại AI: chat, ảnh, video, chép lời, phân tích nhạc và model D3.

Kiểm lần cuối: 2026-12-25

[TOC]

## 1. Bắt đầu trong một phút

Phần mềm của bạn đã có sẵn ô "Base URL" và "API key" kiểu OpenAI? Điền ba giá trị này là xong:

| Ô | Giá trị |
|---|---|
| Base URL | `http://ai-hub.local:8131/v1` |
| API key | Key của hub (mục 2) |
| Model | Một `id` lấy từ `GET /v1/models`, ví dụ `cx/gpt-6-luna` |

Phần mềm kiểu Anthropic thì Base URL là `http://ai-hub.local:8131`, không có `/v1`.

**curl** (Git Bash, macOS, Linux)

```bash
KEY="key-của-hub"
curl http://ai-hub.local:8131/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d @- <<'EOF'
{"model":"cx/gpt-6-luna","messages":[{"role":"system","content":"Trả lời ngắn."},{"role":"user","content":"Thủ đô của Pháp?"}]}
EOF
```

**Python** (`pip install openai`)

```python
from openai import OpenAI

hub = OpenAI(base_url="http://ai-hub.local:8131/v1", api_key="key-của-hub")
r = hub.chat.completions.create(
    model="cx/gpt-6-luna",
    messages=[{"role": "system", "content": "Trả lời ngắn."},
              {"role": "user", "content": "Thủ đô của Pháp?"}],
)
print(r.choices[0].message.content)
```

**JavaScript** (Node 18 trở lên, không cần thư viện)

```js
const r = await fetch("http://ai-hub.local:8131/v1/chat/completions", {
  method: "POST",
  headers: { Authorization: "Bearer key-của-hub", "Content-Type": "application/json" },
  body: JSON.stringify({
    model: "cx/gpt-6-luna",
    messages: [{ role: "system", content: "Trả lời ngắn." }, { role: "user", content: "Thủ đô của Pháp?" }],
  }),
});
if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
console.log((await r.json()).choices[0].message.content);
```

**PowerShell**

```powershell
$KEY = "key-của-hub"
$body = @{ model = "cx/gpt-6-luna"; messages = @(
    @{ role = "system"; content = "Trả lời ngắn." }, @{ role = "user"; content = "Thủ đô của Pháp?" }) } | ConvertTo-Json -Depth 5
$r = Invoke-RestMethod http://ai-hub.local:8131/v1/chat/completions -Method Post -Headers @{ Authorization = "Bearer $KEY" } `
    -ContentType "application/json" -Body ([Text.Encoding]::UTF8.GetBytes($body))
$r.choices[0].message.content
```

Các ví dụ `curl` bên dưới viết cho Git Bash, macOS và Linux. Chúng đưa JSON vào bằng `-d @- <<'EOF'`, vì trên Windows `curl` làm hỏng chữ có dấu viết thẳng trên dòng lệnh (`ề` thành `?`), nhiều khi không báo lỗi.

## 2. Địa chỉ và key

**Địa chỉ.** Cổng 8131, HTTP thường, chỉ trong mạng LAN hoặc Tailscale. Gọi từ địa chỉ khác (Internet) thì hub trả 403 với `reason` là `not_local_network`, kể cả khi key đúng.

| Phần mềm chạy ở đâu | Dùng |
|---|---|
| Máy khác trong LAN | `http://ai-hub.local:8131` |
| Máy không tìm được tên `ai-hub.local` (điện thoại, một số máy ảo) | IP của máy chủ. Lấy IP bằng `ping ai-hub.local` trên một máy tìm được tên |
| Trong Docker trên chính máy chủ | `http://host.docker.internal:8131` |
| Trên chính máy chủ | `http://127.0.0.1:8131` (dùng chữ `localhost` thì mỗi lần gọi chậm thêm khoảng 2 giây) |

**Key.** Gửi bằng một trong hai header:

- `Authorization: Bearer <key>` (viết đúng chữ `Bearer`, một dấu cách)
- `x-api-key: <key>`

Lấy key ở đâu: chủ hub mở file `.nats-lan\router-key.txt` trong thư mục người dùng trên máy chủ. Máy tham gia bằng dòng lệnh có `-GiveApiKey` thì có sẵn file đó ở cùng chỗ:

```powershell
$KEY = (Get-Content "$env:USERPROFILE\.nats-lan\router-key.txt").Trim()
```

Không cần key: `/v1/hub`, `/health`, `/v1/systemone`, link ảnh và video `/v1/media/...`, các trang tài liệu này, và trang quản lý ở `/`.

**Trang quản lý.** Mở `http://ai-hub.local:8131/` bằng trình duyệt để xem máy, model và dùng thử. Tài liệu API này ở `/docs` (trước đây cũng ở `/`).

**Giữ key ở phía máy chủ của ứng dụng.** Đường truyền không mã hoá, và JavaScript trong trang web không gọi thẳng hub được (hub không trả header CORS).

## 3. Chọn đường gọi

| Bạn muốn | Gọi | `kind` của model | Mục |
|---|---|---|---|
| Chat, hỏi về ảnh, gọi hàm | `POST /v1/chat/completions` | `chat` | 4 |
| Chat, cần JSON đúng schema | `POST /v1/responses` | `chat` | 4.4 |
| Chat từ phần mềm viết cho Claude | `POST /v1/messages` | `chat` | 4 |
| Tạo ảnh, chờ tới khi xong | `POST /v1/images/generations` | `image` | 5 |
| Tạo ảnh, hỏi kết quả sau | `POST /v1/images/tasks` | `image` | 5.1 |
| Sửa ảnh | `POST /v1/images/edits` | `image` | 5.2 |
| Tạo video | `POST /v1/videos` | `video` | 6 |
| Chép lời từ âm thanh | `POST /v1/audio/transcriptions` | `stt` | 7 |
| Chấm điểm, gắn nhãn, mô tả nhạc | `POST /v1/files` rồi `POST /v1/jobs` | `local` | 8 |
| Hỏi model D3 | `POST /v1/systemone` | `decision` | 9 |
| Xem những việc đang chạy và đang chờ | `GET /v1/queue` | | 8 |
| Xem hub còn sống không | `GET /health` | | 3.2 |
| Biết đây là hub nào | `GET /v1/hub` | | 3.3 |
| Xem các máy, đổi tên máy | `GET /v1/machines`, `PATCH /v1/admin/machines/{id}` | | 3.4 |
| Mời máy mới vào hub | `POST`, `GET`, `DELETE /v1/admin/invite` | | 3.5 |
| Mở trang quản lý đã đăng nhập sẵn | `POST /v1/admin/login-code`, `POST /v1/login` | | 3.5.1 |
| Cài, chuyển, gỡ model trong LAN | `/v1/admin/models` | | 3.6 |

Chưa biết chọn model nào thì bắt đầu bằng: chat `cx/gpt-6-luna`, ảnh `muse-image`, video `muse-video`, chép lời `cx/transcribe`.

### 3.1 Danh sách model

```bash
curl -H "Authorization: Bearer $KEY" http://ai-hub.local:8131/v1/models
```

```json
{"object":"list","data":[
  {"id":"cx/gpt-6-luna","object":"model","kind":"chat","status":"ready","endpoint":"/v1/chat/completions"},
  {"id":"muse-image","object":"model","kind":"image","status":"ready","endpoint":"/v1/images/generations"},
  {"id":"audiobox","object":"model","kind":"local","status":"loadable","endpoint":"/v1/jobs",
   "machines":[{"machine":"WORKER-PC","state":"loadable","vram_total_mb":16380,"vram_free_mb":4100,"device":null,"vram_mb":2100}]},
  {"id":"muse-spark","object":"model","kind":"chat","status":"offline","endpoint":"/v1/chat/completions","reason":"proxy_failed"}],
 "sources":{"9router":"ready","muse-studio":"ready","hub":"ready"},
 "not_installed":[]}
```

- `id`: gửi lại **đúng từng ký tự**, gồm cả tiền tố như `cx/`. Danh sách thay đổi theo tài khoản, nên hỏi lại thay vì viết cứng.
- `endpoint`: đường gọi của model đó.
- `status`: `ready` gọi được ngay; `busy` đang bận, job sẽ xếp hàng; `loadable` đã cài, lần gọi đầu chậm vì phải nạp; `offline` không dùng được. Với model `cx/`, `oc/`, `mmf/`, `ready` chỉ có nghĩa là có trong danh sách.
- `machines`: với model chạy trong LAN, máy nào đang phục vụ, VRAM còn trống, `device` là `cuda` hay `cpu` (trống khi model chưa nạp hoặc không báo), và `vram_mb` là số MB model cần khi nạp (`null` khi model không khai). `machine_id` là mã của máy (mục 3.4), để phân biệt hai máy trùng tên; máy chạy bản cũ không có.
- Model cài trong LAN có `kind` là `chat`, `embedding` hoặc `local` và chỉ có mặt sau khi đã chạy được một lần. Máy của nó tắt thì model vẫn có trong danh sách với `offline`; gỡ rồi thì mất hẳn.
- `reason`: chỉ có khi `offline`, ở model và ở từng máy trong `machines`. Là một mã ngắn, gặp mã lạ thì coi như không rõ lý do:

| `reason` | Nghĩa là |
|---|---|
| `proxy_failed` | Tài khoản Muse bị tắt vì proxy không qua được kiểm tra |
| `no_account` | Không có tài khoản Muse nào đang bật |
| `no_profile` | Chưa chọn tài khoản Flow |
| `bridge_down` | Không hỏi được danh sách tài khoản Flow: ego lite hoặc cầu nối Flow trên máy chủ chưa cài hay không trả lời |
| `not_signed_in`, `no_access` | Không tài khoản Flow nào đã chọn đăng nhập được, hoặc không có quyền dùng Flow (mục 3.7) |
| `no_heartbeat` | Máy có model đã ngừng báo về hub |
| `stopped` | Máy vẫn báo về hub nhưng model không chạy |

- `profiles`: chỉ có ở `flow-*` khi hub tự làm (mục 3.7), là tên các tài khoản Flow gửi được trong trường `profile`.
- `sources`: nguồn nào `offline` thì model của nguồn đó không có trong `data`.
- `not_installed`: nguồn (`9router`, `muse-studio`) chưa bao giờ trả lời hub này. Coi là chưa cài, không phải lỗi. Đã từng trả lời rồi ngừng thì chỉ là `offline`.
- Lần đầu sau 5 phút không ai hỏi có thể mất tới 25 giây; bình thường khoảng 1 giây.

### 3.2 Hub còn sống không

`GET /health` không cần key, trả lời trong vài chục mili giây:

```json
{"gateway":"ok","registry":[{"machine":"WORKER-PC","capability":"d3","state":"ready","age":5.2,
  "vram_total_mb":16380,"vram_free_mb":4100,"device":"cuda"}]}
```

`registry` là các model chạy trong LAN; `age` là số giây từ lần báo gần nhất, quá 30 là máy đã im. `vram_total_mb`, `vram_free_mb`, `device` là `null` khi máy không báo. Hub hỏng thì mã là 503.

### 3.3 Đây là hub nào

`GET /v1/hub` không cần key:

```json
{"hub_id":"9a1f03c4d5e6b7a8","name":"PC-A","version":"1.0.0","epoch":1,
 "host_id":"3f9c2b7a1d4e4f8a9b0c1d2e3f405162"}
```

`hub_id` lấy từ chứng chỉ của hub nên không đổi khi hub đổi địa chỉ (`null` khi hub không có chứng chỉ). Mọi câu
trả lời của hub có header `X-AI-Hub` mang mã này.

`epoch` là số lần hub đã đổi máy chủ (1 là máy chủ đầu tiên), `host_id` là mã của máy chủ hiện tại. Hai máy chủ của
cùng một hub thì máy có `epoch` lớn hơn là máy đúng. Máy trả lời không còn là máy chủ thì `epoch` là 0, `host_id` rỗng.

### 3.4 Các máy trong hub

`GET /v1/machines` liệt kê mọi máy đã ghép, kể cả máy chưa có model nào:

```json
{"machines":[{"id":"3f9c2b7a1d4e4f8a9b0c1d2e3f405162","name":"PC-A","os":"windows","online":true,"age":3.1,
  "version":"1.0.0","gpu":{"name":"NVIDIA GeForce RTX 4080","type":"cuda","total_mb":16376,"free_mb":4100},
  "ram_mb":32600,"disk_free_mb":210000,"accept_installs":true,"via":"lan","duplicate_id":false}],
 "addrs":["192.168.1.20","100.64.0.7","may-chu.example.ts.net"]}
```

- `id` không đổi khi đổi tên. `online` là `false` khi máy im quá 30 giây. `gpu` là `null` khi máy không có GPU dùng
  được; trên Mac chip Apple, `total_mb` là phần bộ nhớ chung mà GPU dùng được.
- `via`: máy đang nối tới hub qua `lan` hay `tailscale`.
- `duplicate_id`: hai máy đang chạy với cùng một mã (thường do chép thư mục `.nats-lan` sang máy khác).
- `addrs`: các địa chỉ của chính máy chủ hub, để máy khác gọi tới: địa chỉ LAN, rồi địa chỉ và tên Tailscale nếu có. Danh sách rỗng khi máy chủ không có mạng.
- Máy chạy bản cũ không có trong danh sách này, nhưng model của nó vẫn được phục vụ.

Đổi tên máy hoặc bật tắt việc nhận lệnh cài; máy đó tự lưu rồi mới trả lời, nên nó phải đang online:

```bash
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name":"May phong khach","accept_installs":false}' http://ai-hub.local:8131/v1/admin/machines/<id>
```

Trả về đối tượng máy như trên. Lỗi có thêm `reason`: 404 `no_such_machine`, 503 `machine_offline`, 409
`duplicate_machine`, 422 `bad_name` (rỗng, quá 40 ký tự, có ký tự điều khiển) hoặc `bad_request`.

### 3.5 Mời máy mới

```bash
curl -X POST -H "Authorization: Bearer $KEY" http://ai-hub.local:8131/v1/admin/invite
```

```json
{"status":"waiting","expires_at":"2027-01-01T10:10:00Z","addrs":["192.168.1.30"],"code":"12345678",
 "command":"powershell -NoProfile ..."}
```

Mã 8 số dùng được một lần, trong 10 phút. Gõ mã trong ứng dụng ở máy mới, hoặc dán `command` vào máy Windows mới.
Không tự thấy hub thì gõ một địa chỉ trong `addrs`. Đang có mã còn sống thì `POST` trả lại chính mã đó.

- `GET` cùng đường: `status` là `waiting`, `paired` (kèm `peer`), `expired`, `exhausted` (sai quá năm lần) hoặc
  `cancelled`. `code` và `command` chỉ có khi `waiting`.
- `DELETE` huỷ mã, trả 204.
- Lỗi có `reason`: 404 `no_invite` (chưa mời lần nào), 409 `pair_port_in_use` (cổng 8132 đang bị giữ, thường là cửa sổ
  `invite.ps1`), 409 `not_host`, 503 `lan_disabled` (hub chỉ nghe trên chính máy chủ) hoặc `no_lan_address`.

#### 3.5.1 Mã đăng nhập dùng một lần

Để mở trang quản lý trong trình duyệt mà key không nằm trong địa chỉ hay lịch sử. Chương trình có key xin một mã:

```bash
curl -X POST -H "Authorization: Bearer $KEY" http://ai-hub.local:8131/v1/admin/login-code
```

```json
{"code":"<22 ký tự>","expires_in":60}
```

rồi mở `http://ai-hub.local:8131/#code=<mã>`. Trang tự đổi mã lấy key bằng `POST /v1/login` với `{"code":"<mã>"}` (không
cần key, trả về `{"key":"..."}`) và xoá mã khỏi thanh địa chỉ.

- Mã dùng được một lần, trong 60 giây; chỉ 8 mã mới nhất còn dùng được.
- Lỗi của `POST /v1/login`: 403 `bad_code` (đã dùng, hết hạn hoặc sai), 403 `foreign_origin` (gọi từ trang web khác).

### 3.6 Cài model từ Hugging Face

Dán link, hub chọn máy, máy đó tự tải, tự kiểm và chạy thử. Gọi được từ mọi máy có key.

**Xem trước**, không tải trọng số, trả lời trong 15 giây:

```bash
curl -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"source":"https://huggingface.co/Qwen/Qwen3-8B-GGUF"}' http://ai-hub.local:8131/v1/admin/models/inspect
```

- `options` là các bản nén, mỗi bản có `download_bytes`, `vram_mb`, `suggested_machine` và bảng `machines`. Máy không đủ có `reason` (`offline`, `pair_again`, `old_worker`, `duplicate_machine`, `installs_off`, `gpu_type`, `vram`, `disk`) kèm `need_mb` và `have_mb`. `cpu: true` là chạy bằng CPU, chậm hơn nhiều.
- `unsupported` khác `null` là không cài được: `reason` là `needs_code`, `unknown_type` hoặc `use_gguf`, `type` là loại model theo Hugging Face (`null` khi không rõ). `use_gguf` thì chọn một repo trong `gguf_repos`. `access: false` là phải xin quyền trên trang model rồi nhập token.
- `license.warning`: `missing`, `non_commercial` hoặc `custom`. Chỉ cài model từ nguồn bạn tin.

**Cài**: gửi lại `repo` và `commit` vừa xem. `file`, `name`, `machine`, `context` không bắt buộc:

```bash
curl -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"repo":"Qwen/Qwen3-8B-GGUF","commit":"<40 ký tự>"}' http://ai-hub.local:8131/v1/admin/models
```

Trả 202 cùng đối tượng model. `GET /v1/admin/models` cho biết tiến độ:

```json
{"hf_token":false,"models":[{"name":"qwen3-8b-q4-k-m","rev":1798300000000,"repo":"Qwen/Qwen3-8B-GGUF","commit":"...",
  "kind":"chat","runner":"llama","license":"apache-2.0","context":8192,"vram_mb":6447,"install_id":"...",
  "machine":{"id":"3f9c2b7a1d4e4f8a9b0c1d2e3f405162","name":"PC-A","online":true},
  "state":"downloading","bytes_done":2100000000,"bytes_total":5027783488,"runner_bytes":0,"error":null,"move":null}],"recipes":[]}
```

- `state` đi qua `pending`, `downloading`, `preparing`, `testing`, `ready`; hỏng thì `failed` kèm `error.code` và `error.message`. Lỗi mạng tự thử lại. Máy tắt giữa chừng thì khi bật lại làm tiếp.
- `runner_bytes` là phần của `bytes_total` dành cho bộ chạy model (llama.cpp), tải trước file model; bằng 0 khi máy đã có sẵn.
- `recipes` là các công thức có sẵn; gửi `repo` của một công thức vào `source` ở bước xem trước để cài nó.
- `move` khác `null` là model đang chuyển sang máy khác; máy cũ vẫn phục vụ tới khi máy mới chạy thử xong.

**Sửa và gỡ** phải nêu `rev` đang thấy. Model đã bị đổi từ lúc đó thì nhận 409 `changed`, bản mới nhất nằm ở `details.model`, và không có gì xảy ra:

| Việc | Gọi |
|---|---|
| Chuyển máy (chọn lại máy đang giữ là huỷ chuyển) | `PATCH /v1/admin/models/{name}` với `{"rev":...,"machine":"<id>"}` |
| Thử cài lại | `PATCH /v1/admin/models/{name}` với `{"rev":...,"retry":true}` |
| Gỡ, xoá file | `DELETE /v1/admin/models/{name}?rev=...` |
| Để hub quản lý model đã dựng tay (cần có công thức cùng tên) | `POST /v1/admin/models/adopt` với `{"name":"..."}` |
| Lưu, xoá token Hugging Face cho mọi máy | `PUT /v1/admin/hf-token` với `{"token":"hf_..."}`, `DELETE /v1/admin/hf-token` |

| Mã | `reason` |
|---|---|
| 404 | `no_such_model` |
| 409 | `changed`, `no_machine` (bảng máy ở `details.machines`), `not_eligible` (`details.machine`), `not_failed`, `old_worker`, `jobs_waiting` |
| 422 | `bad_source`, `repo_not_found`, `unsupported`, `unsafe_file`, `bad_name`, `name_taken`, `bad_request` |
| 502 | `hf_unreachable`, `hf_rate_limited` |
| 503 | `hub_unreachable` |

### 3.7 Google Flow của hub

Hub tự tạo ảnh và video bằng tài khoản Google Flow của chủ hub, chỉ cần thêm trình duyệt ego lite. Mặc định tắt: khi đó `flow-*` được chuyển tới `muse-studio` nếu có. Bật thì `flow-image` và `flow-video` do hub làm, cách gọi giữ nguyên (mục 5 và 6). Hiện chỉ chạy khi máy chủ là Windows.

| Việc | Gọi |
|---|---|
| Xem trạng thái | `GET /v1/admin/services` |
| Bật, thử lại, tắt | `POST /v1/admin/services/{name}` với `{"enabled":true,"accept_third_party":true}` hoặc `{"enabled":false}`; `name` là `flow`. Trả 202 |
| Chọn tài khoản cho hub dùng (danh sách gửi lên thay danh sách cũ) | `PUT /v1/admin/services/flow/profiles` với `{"ids":["1"]}`. Trả 200 |
| Kiểm một tài khoản: mở trang Flow rồi đóng, không tạo gì, mất tới 2 phút | `POST /v1/admin/services/flow/check` với `{"id":"1"}`. Trả 200 khi kiểm xong |

Mỗi tài khoản Flow là một profile trong ego lite, nên trong JSON nó nằm ở `profiles`. `GET` trả `{"services":[...]}`; ba đường còn lại trả thẳng đối tượng dịch vụ:

```json
{"services":[{"name":"flow","title":"Google Flow","state":"needs_action","step":null,"steps":null,"error":null,
  "version":"0.1.0","update":null,"admin_url":null,
  "todo":[{"id":"ego","title":"Cài ego lite","help":"...","done":true},
          {"id":"profile","title":"Tạo tài khoản trong ego lite","help":"...","done":true},
          {"id":"selected","title":"Chọn tài khoản cho hub dùng","help":"...","done":true},
          {"id":"signed_in","title":"Đăng nhập Google Flow","help":"...","done":null}],
  "profiles":[{"id":"1","name":"flow_01","selected":true,"missing":false,"status":null,"message":null,"checked_at":null}],
  "third_party":{"name":"ego lite","maker":"Citro Labs","url":"https://lite.ego.app/","installed":true,"can_install":true}}]}
```

- `state`: `off`, `installing`, `needs_action` (còn việc phải làm tay, xem `todo`), `running`, `failed`, `unsupported`.
- `step` và `steps` là số, chỉ có khi `installing`: bước 1 cài ego lite, bước 2 mở ego lite và đọc danh sách tài khoản. Máy đã có ego lite thì bắt đầu từ bước 2.
- `error` chỉ có khi `failed`: `{"code","message"}`, `code` là `install_failed`, `ego_not_opened` hoặc `ego_no_answer`. Gửi lại lệnh bật để thử lại.
- `todo` xếp theo thứ tự phải làm. `done` là `null` khi chưa biết, ví dụ chưa kiểm tài khoản nào.
- `profiles[].status`: `null` (chưa biết), `ok`, `not_signed_in`, `no_access`, `no_credits`, `needs_consent`, `error`; lấy từ lần kiểm hoặc lần tạo gần nhất, `checked_at` là giây Unix. `missing: true` là tài khoản đã chọn nhưng không còn trong ego lite. ego lite đang đóng thì đây là danh sách đọc được lần cuối.
- ego lite là phần mềm của Citro Labs, hub không ghim được mã băm. Hub chỉ cài nó (bằng winget) khi có `accept_third_party: true`. `can_install: false` là máy không có winget: tải ở `url` rồi tự cài.
- **Việc chủ hub phải tự làm trên máy chủ:** tạo một profile trong ego lite, đăng nhập Google Flow trong profile đó, và đồng ý điều khoản tải file của Google (mục 6). Hub không hỏi và không lưu mật khẩu Google.
- Google có thể hạn chế tài khoản dùng tự động.

| Mã | `reason` |
|---|---|
| 404 | `no_such_service` |
| 409 | `needs_consent` (cần `accept_third_party`), `unsupported`, `busy` (đang cài, đang tạo hoặc có việc chờ, chưa kiểm được) |
| 422 | `bad_request`, `unknown_profile` |
| 503 | `bridge_down` (chưa cài ego lite) |

## 4. Chat

Model `kind: chat`. Ba dạng gọi, chọn dạng mà phần mềm của bạn đã có sẵn:

| Đường gọi | Dạng | Dùng khi |
|---|---|---|
| `POST /v1/chat/completions` | OpenAI Chat Completions | Hầu hết phần mềm, gọi hàm (tool), ảnh đầu vào |
| `POST /v1/responses` | OpenAI Responses | Cần JSON đúng theo schema từ model `cx/*` |
| `POST /v1/messages` | Anthropic Messages | Phần mềm viết cho Claude |

**Chọn model**

| Tiền tố | Nguồn | Ghi chú |
|---|---|---|
| `cx/` | Tài khoản ChatGPT của chủ hub | Hiểu ảnh, gọi hàm. Dùng chung hạn mức với chủ hub (đầy lại mỗi 5 giờ và mỗi tuần) |
| `cx/...[1m]` | Như trên | Cùng model, nhận đầu vào dài hơn (872.000 token với `gpt-6-*` và `gpt-5.6-*`) |
| `oc/` | Miễn phí | Danh sách hay thay đổi, hỏi `GET /v1/models` trước khi dùng |
| `mmf/` | Nguồn khác trong 9router | Chưa thử với tài liệu này |
| `free` | Miễn phí | Tự chuyển model khi một model lỗi; trường `model` trong phản hồi cho biết model nào đã trả lời |
| `muse-` | Meta AI | Xem mục 4.5 |
| Tên không có tiền tố, như `qwen3-8b-q4-k-m` | Model cài trên một máy trong LAN | Xem mục 4.6 |

### 4.1 Câu hỏi đơn giản

```bash
curl http://ai-hub.local:8131/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -H "X-9Router-Token-Saver: off" -d @- <<'EOF'
{"model":"cx/gpt-6-luna","messages":[{"role":"system","content":"Trả lời một từ."},{"role":"user","content":"Thủ đô của Pháp?"}]}
EOF
```

```json
{"id":"resp_00d7...","object":"chat.completion","created":1798173828,"model":"gpt-6-luna",
 "choices":[{"index":0,"message":{"role":"assistant","content":"paris"},"finish_reason":"stop"}],
 "usage":{"prompt_tokens":24,"completion_tokens":6,"total_tokens":30}}
```

**Nên luôn gửi `X-9Router-Token-Saver: off`.** Không có header này, dịch vụ phía sau tự chèn một đoạn hướng dẫn viết code vào mọi câu chat (thêm khoảng 360 token) và câu trả lời bị ảnh hưởng.

Trường của yêu cầu:

| Trường | Bắt buộc | Ghi chú |
|---|---|---|
| `model` | có | Đúng `id` trong `GET /v1/models`, gồm cả tiền tố |
| `messages` | có | `role`: `system`, `user`, `assistant`, `tool`. `content` là chuỗi, hoặc mảng phần `text` và `image_url` |
| `stream` | không | `true` để nhận từng phần (SSE) |
| `tools`, `tool_choice` | không | Dạng hàm của OpenAI. Chạy đủ vòng với `cx/*` |
| `reasoning_effort` | không | `low`, `medium`, `high`...; mức nào dùng được tuỳ model |
| `max_tokens` | không | `cx/*` **bỏ qua** trường này; muốn ngắn thì nói trong câu lệnh. `oc/*` có theo, và phần suy nghĩ cũng tính vào đó |
| `response_format` | không | `cx/*` **bỏ qua** trường này; cần JSON chắc chắn thì dùng mục 4.4 |

Luôn gửi một tin nhắn `system`. Thiếu nó, `cx/*` tốn thêm khoảng 2.500 token mỗi câu. Dịch vụ phía sau **không báo lỗi khi thiếu `messages`** hoặc viết sai tên trường này: nó vẫn trả 200 với một câu vô nghĩa, nên hãy tự kiểm trước khi gửi.

### 4.2 Nhận từng phần (stream)

Thêm `"stream": true`. Mỗi sự kiện là một dòng `data: {...}`; chữ mới nằm ở `choices[0].delta.content`.

- Dừng khi thấy `finish_reason` khác rỗng **hoặc** khi kết nối đóng. Đừng chỉ chờ `data: [DONE]`: `cx/*` không gửi dòng đó.
- Kiểm `choices` có phần tử trước khi đọc `choices[0]`: `oc/*` gửi sự kiện cuối với `choices` rỗng.
- Số token trong stream của `cx/*` cao hơn thực tế khoảng 2.000.

### 4.3 Hỏi về một ảnh, gọi hàm

Ảnh gửi bằng data URL:

```json
{"model":"cx/gpt-6-luna","messages":[{"role":"user","content":[
  {"type":"text","text":"Trong ảnh có gì?"},
  {"type":"image_url","image_url":{"url":"data:image/png;base64,iVBORw0..."}}]}]}
```

Gọi hàm: gửi `tools`; model trả `finish_reason: "tool_calls"` và `message.tool_calls[]` (`arguments` là chuỗi JSON). Chạy hàm, rồi gọi lại với tin nhắn `{"role":"tool","tool_call_id":"...","content":"..."}`.

### 4.4 Nhận JSON đúng schema

Với `cx/*`, dùng `POST /v1/responses` và `text.format`:

```json
{"model":"cx/gpt-6-luna",
 "input":"Ảnh có hình tròn đỏ. Cho biết hình và màu.",
 "text":{"format":{"type":"json_schema","name":"hinh","strict":true,
   "schema":{"type":"object","properties":{"shape":{"type":"string"},"color":{"type":"string"}},
             "required":["shape","color"],"additionalProperties":false}}}}
```

Câu trả lời nằm ở `output[]` có `type: "message"`, trong `content[0].text`: `{"shape":"hình tròn","color":"đỏ"}`. Ở đường gọi này, lời nhắc hệ thống đặt trong trường `instructions`; cũng nên gửi `X-9Router-Token-Saver: off` như mục 4.1.

### 4.5 Chat với Muse Spark

Model `muse-spark` (Meta AI) dùng được ở cả ba đường gọi trên: hiểu ảnh, đọc PDF và văn bản, trả JSON theo schema.

- `response_format` có tác dụng: máy chủ kiểm JSON, sai thì nhờ Muse sửa tối đa 2 lần, vẫn sai thì trả 502.
- Muốn gọi hàm phải gửi thêm header `X-Muse2api-Tool-Protocol: 1`. Không có header này thì `tools` bị bỏ qua. `/v1/responses` không gọi hàm.
- `usage` luôn bằng 0; `max_tokens` và `temperature` không có tác dụng.
- Muốn nối tiếp một cuộc trò chuyện nhanh hơn: gửi `X-Session-Id` riêng cho từng cuộc (nhớ 10 phút). Vẫn phải gửi đủ lịch sử tin nhắn.
- Thời gian: 2 đến 50 giây. Tài khoản Muse đang tạo video thì không chat được; hết chỗ thì trả 502 `All accounts are busy, wait timed out`.

### 4.6 Chat với model trong LAN

Model cài trên một máy của hub gọi như OpenAI: chỉ cần địa chỉ, key và tên model. Nội dung không ra khỏi mạng LAN. Chat dùng `POST /v1/chat/completions`, embedding dùng `POST /v1/embeddings`; gọi sai đường thì nhận 422 `wrong_endpoint`, đường đúng nằm ở `details.endpoint`. `/v1/responses` và `/v1/messages` không dùng được với các model này.

```bash
curl -N http://ai-hub.local:8131/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -H "X-AI-Client: tro-ly" \
  -d '{"model":"qwen3-8b-q4-k-m","stream":true,"messages":[{"role":"user","content":"Xin chào"}]}'
```

- `"stream": true` kết thúc bằng `data: [DONE]`. Kết nối đóng mà chưa thấy dòng đó nghĩa là câu trả lời bị cắt.
- Câu trả lời có header `X-AI-Machine` (mã máy đã chạy, mục 3.4).
- Ảnh phải nằm ngay trong yêu cầu, dạng `data:image/...;base64,` với file PNG, JPEG, GIF hoặc WebP. Hub không tải ảnh từ địa chỉ mạng: 422 `remote_media_not_allowed`. Thân yêu cầu tối đa 32 MB.
- Mỗi model trả lời một yêu cầu một lúc. Yêu cầu sau xếp hàng chung với các job và được chia lượt theo `X-AI-Client` (mục 8). Quá 60 giây chưa tới lượt, hoặc card chưa đủ chỗ, thì nhận 503 `busy` kèm `Retry-After`. Thời gian nạp model không tính vào 60 giây đó.
- Ngắt kết nối là model ngừng viết. Bỏ đi lúc model đang nạp thì nó vẫn nạp xong, để lần gọi sau dùng được ngay.

| Mã | `reason` | Nghĩa là |
|---|---|---|
| 413 | `too_large` | Thân yêu cầu quá 32 MB |
| 422 | `wrong_endpoint`, `remote_media_not_allowed`, `bad_request` | Sửa yêu cầu |
| 429 | `caller_full`, `line_full` | Quá nhiều yêu cầu đang chờ model này |
| 502 | `load_failed`, `model_failed`, `machine_lost` | Model không nạp được, dừng giữa chừng, hoặc máy ngừng trả lời |
| 503 | `busy`, `stopping`, `model_offline`, `hub_unreachable` | Chưa tới lượt, máy đang dừng, máy đang tắt, hoặc hub mất kết nối |

## 5. Tạo ảnh

`POST /v1/images/generations`, chờ tới khi có ảnh.

| Model | Nguồn | Trả về | Ghi chú |
|---|---|---|---|
| `muse-image` | Meta AI | link | Nhận ảnh mẫu. Bận thì xếp hàng |
| `flow-image` | Google Flow | link | Nhận ảnh mẫu. Mỗi lúc một việc, bận thì chờ tới lượt trong hạn `timeout` |
| `cx/gpt-image-2` và các model `cx/...image...` | ChatGPT của chủ hub | base64 | JSON to (khoảng 8 MB cho một ảnh) |

```bash
curl http://ai-hub.local:8131/v1/images/generations \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d @- <<'EOF'
{"model":"muse-image","prompt":"thuyền giấy đỏ trên mặt hồ, tranh màu nước","aspect_ratio":"16:9"}
EOF
```

```json
{"created":1798162609,"data":[{"revised_prompt":"thuyền giấy đỏ trên mặt hồ, tranh màu nước",
 "url":"http://ai-hub.local:8131/v1/media/4cc7920ae4a5464395a5affc14c352e7.webp",
 "size":"auto","kind":"image","bytes":1102902}]}
```

Mở `data[0].url` là có ảnh (không cần key). Với `cx/*`, ảnh nằm trong `data[0].b64_json`.

| Trường | Model | Ghi chú |
|---|---|---|
| `model` | tất cả | Bắt buộc |
| `prompt` | tất cả | Bắt buộc. Với Flow, hub nhận tối đa 15.000 ký tự |
| `async` | `muse-*` | `true`: nhận ngay một tác vụ (mã 202) như mục 5.1 |
| `aspect_ratio` | `muse-*`, `flow-*` | `16:9`, `9:16`, `1:1`, `4:3`, `3:4`. Muse coi là gợi ý; Flow mặc định `16:9` |
| `response_format` | `muse-*`, `flow-*` | `url` (mặc định) hoặc `b64_json` |
| `images` | `muse-*`, `flow-*` | File mẫu: data URL, link **công khai** hoặc base64. Tối đa 10 file, 40 MB mỗi file, 100 MB tổng. Muse nhận ảnh, video, âm thanh, PDF, và gọi tên trong `prompt` bằng `@Image1`, `@Image2`. Flow chỉ nhận ảnh |
| `profile` | `flow-*` | `auto` (mặc định) hoặc tên tài khoản Flow |
| `timeout` | `muse-*`, `flow-*` | 10 tới 600 giây, mặc định 240 |

- `n` không có tác dụng: mỗi yêu cầu một ảnh.
- Dùng `images` (danh sách) cho ảnh mẫu. Gửi danh sách trong trường `image` thì bị bỏ qua mà không báo lỗi.
- **Tắt tự gửi lại khi gọi `flow-*`.** Lỗi có `reason` là `timeout`, `error`, `failed` hoặc `declined` nghĩa là Flow có thể đã tạo và đã tính lượt; gửi lại là tạo và trả thêm lần nữa. Hub kèm header `x-should-retry: false` để OpenAI SDK không tự gửi lại các lỗi này. Phần mềm khác không đọc header đó thì phải tự tắt (retry về 0). Với OpenAI SDK cũng nên đặt `max_retries=0`: SDK vẫn tự gửi lại khi nó hết giờ chờ hoặc đứt kết nối.
- Tài khoản Flow có số lượt ảnh giới hạn mỗi ngày. Hết lượt thì `auto` chuyển sang tài khoản đã chọn kế tiếp; hết cả thì trả 402 kèm lời của Flow, gồm cả lúc có lượt lại.
- Khi hub tự làm Flow (mục 3.7), file mẫu của `flow-*` là data URL, base64, hoặc link `/v1/media/flow-...` của chính hub. Link khác trả 422 `remote_media_not_allowed`: hub không tải hộ địa chỉ người khác đưa. Muse vẫn nhận link công khai.
- Các link khác của hub không dùng làm ảnh mẫu được. Tải ảnh về rồi gửi lại bằng data URL.
- Flow đang bận thì yêu cầu chờ tới lượt. Hết `timeout` mà chưa tới lượt thì trả 429 `busy`; đã có 10 việc chờ thì trả 429 `queue_full`. Cả hai chưa tạo gì, gửi lại được. Tới lượt rồi mới tính `timeout` cho việc tạo, nên hãy đặt hạn chờ của phần mềm gấp đôi `timeout` cộng 2 phút. Ngắt kết nối khi đang chờ là bỏ lượt.
- Lỗi của Flow do hub làm có `reason`, cho biết gửi lại có an toàn không (tác vụ video hỏng cũng có `reason` này):

| `reason` | Đã tạo gì chưa |
|---|---|
| `busy`, `queue_full`, `flow_off`, `bridge_down`, `no_profile`, `not_signed_in`, `no_access`, `needs_consent`, `no_credits` | Chưa tạo gì |
| `not_started` | Hết giờ (504) hoặc hỏng (502) trước khi bấm tạo: chưa tạo gì, gửi lại được |
| `declined` | Flow từ chối: sửa `prompt` rồi gửi lại |
| `timeout`, `error`, `failed`, `interrupted` | Có thể đã tạo và đã tính credit: xem trong Google Flow trước khi gửi lại |

- Có ảnh mẫu thì Muse được yêu cầu xoá hết chữ và logo trong kết quả.

### 5.1 Tạo ảnh không phải chờ (chỉ Muse)

Nên dùng cách này khi Muse có thể đang bận: không bị quá hạn, và gửi lại không tạo ảnh thứ hai.

```bash
curl http://ai-hub.local:8131/v1/images/tasks \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -H "Idempotency-Key: don-hang-1234" -d @- <<'EOF'
{"model":"muse-image","prompt":"thuyền giấy đỏ"}
EOF
```

```json
{"id":"task_0f3c9a7b2d4e6f8a1b3c","task_id":"task_0f3c9a7b2d4e6f8a1b3c","object":"image.task","status":"queued","progress":0,"created_at":1798162500}
```

Hỏi lại mỗi 3 tới 5 giây: `GET /v1/images/tasks/{id}`. `status` là `queued`, `processing`, `completed` hoặc `failed`. Xong thì có `url` và `data[0].url`; hỏng thì có `error`. Tải thẳng file: `GET /v1/images/tasks/{id}/content`.

`Idempotency-Key` (tuỳ chọn, tối đa 256 ký tự): gửi lại cùng key và cùng nội dung thì nhận lại đúng tác vụ cũ, kể cả khi nó đã hỏng. Muốn thử lại phải đổi key.

### 5.2 Sửa ảnh (Muse và Flow)

`POST /v1/images/edits`, gửi form hoặc JSON:

```bash
curl http://ai-hub.local:8131/v1/images/edits -H "Authorization: Bearer $KEY" \
  -F model=muse-image -F image=@coc.png -F image=@ban.jpg -F "prompt=<-" <<'EOF'
Đặt cái cốc ở @Image1 lên bàn ở @Image2
EOF
```

Gửi form thì lặp lại trường `image` cho từng file. Gửi JSON thì dùng danh sách `images` (bắt buộc, cùng dạng với mục 5). Phản hồi giống mục 5. Thêm `-F async=true` để nhận tác vụ như mục 5.1 (chỉ Muse).

Với Google Flow, đổi thành `-F model=flow-image` và tả ảnh bằng lời, ví dụ "đổi ảnh này sang ban đêm, giữ nguyên chiếc ô".

## 6. Tạo video

`POST /v1/videos` luôn trả lời ngay bằng một tác vụ; video mất vài phút.

```bash
curl http://ai-hub.local:8131/v1/videos \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d @- <<'EOF'
{"model":"flow-video","prompt":"thuyền giấy trôi trên hồ","duration":5,"aspect_ratio":"16:9","resolution":"720p"}
EOF
```

```json
{"id":"task_7b1e4c9d2a6f8035e1c4","task_id":"task_7b1e4c9d2a6f8035e1c4","object":"video.task","status":"queued","progress":10,"created_at":1798162500}
```

Hỏi lại mỗi 10 giây: `GET /v1/videos/{id}`. Khi `status` là `completed`, link nằm ở `url`. Tải thẳng file: `GET /v1/videos/{id}/content`.

| Trường | `muse-video` | `flow-video` |
|---|---|---|
| `model` | Không gửi thì là `muse-video` | Phải ghi rõ `flow-video` |
| `prompt` | Bắt buộc | Bắt buộc, hub nhận tối đa 15.000 ký tự |
| `duration` (giây) | 4 tới 30, mặc định 6 | 3 tới 10, mặc định 5 |
| `aspect_ratio` | `21:9`, `16:9`, `4:3`, `1:1`, `3:4`, `9:16` | `16:9`, `9:16` |
| `resolution` | Chỉ là gợi ý | `360p` hoặc `720p` |
| `images` | Ảnh đầu tiên là khung hình đầu; cùng luật với mục 5 | Ảnh mẫu, nói cách dùng trong `prompt` (ví dụ "dùng ảnh này làm khung hình đầu") |
| `videos` + `video_mode` | `edit` sửa video, `extend` nối dài | Như bên trái, cần đúng một video. Với `extend`, `duration` là số giây nối thêm |
| `profile` | Bỏ qua | `auto` hoặc tên tài khoản Flow |
| `timeout` | 10 tới 600, mặc định 600 | Như bên trái |

- **`flow-video` tiêu credit Google Flow của chủ hub.** Gửi lại yêu cầu là tạo video thứ hai và mất credit lần nữa.
- Đã chạy thật ngày 2026-12-25: video 3 giây 360p từ ảnh tốn 3 credit, khoảng 1 phút; sửa video 3 giây tốn 12, nối dài thêm 3 giây tốn 9, mỗi việc khoảng 2 phút. Giá do Google đặt và có thể đổi.
- `edit` và `extend` trên Flow trả video 720p dù gửi `resolution` là `360p`. Video của `extend` gồm cả đoạn gốc và đoạn nối thêm.
- Video gửi cho Flow để sửa: Google giới hạn đoạn sửa 10 giây (15 giây với gói AI Plus, Pro, Ultra), và video dài hơn 30 giây phải cắt trước.
- Lỗi 503 nhắc tới "I agree": tài khoản Flow đó chưa đồng ý điều khoản tải file của Google. Chủ hub mở Flow bằng tài khoản đó, thêm một ảnh rồi một video bất kỳ, bảng hỏi hiện ra thì bấm "I agree, do not show again". Mỗi tài khoản làm một lần.
- Flow chỉ làm một việc mỗi lúc. Khi hub tự làm (mục 3.7), tác vụ chờ tới lượt ở `queued`; hết `timeout` mà chưa tới lượt thì `failed` với `reason` là `busy`, chưa tạo gì. Đã có 10 việc chờ thì trả 429 `queue_full`. Khi `flow-*` còn do `muse-studio` làm: đang bận là `failed` ngay với `a Flow generation is already running`.
- Tác vụ Flow do hub làm có `id` dạng `flow-<32 ký tự hex>`; khi `failed` có thêm `reason`. `interrupted` là hub khởi động lại giữa chừng: video có thể đã được tạo và tính credit, hãy xem trong Google Flow trước khi gửi lại.
- Không có cách huỷ tác vụ.

### 6.1 Link ảnh và video

- Link có dạng `http://ai-hub.local:8131/v1/media/{name}`, dùng đúng địa chỉ mà phần mềm của bạn đã gọi. Ai trong mạng có link đều mở được, không cần key.
- File của Muse bị xoá sau 3 ngày. Muốn giữ thì tải về. File `flow-...` do hub tạo thì không tự xoá.
- Hỗ trợ `Range` để tua video.

## 7. Chép lời từ âm thanh

`POST /v1/audio/transcriptions`, dạng OpenAI Whisper, gửi file bằng form. Model: `cx/transcribe`.

```bash
curl http://ai-hub.local:8131/v1/audio/transcriptions \
  -H "Authorization: Bearer $KEY" -F "file=@giong-noi.wav" -F "model=cx/transcribe"
```

```json
{"text":"The quick brown fox jumps over the lazy dog. The meeting starts at nine thirty."}
```

- Trả về toàn bộ lời trong `text`, không có mốc thời gian. `response_format` chỉ nhận `json` hoặc `text`; `verbose_json`, `srt`, `vtt` bị trả 400.
- File 6 giây mất khoảng 1 giây.

`POST /v1/audio/speech` (đọc chữ thành tiếng) có trong router nhưng **chưa có model nào**, gọi sẽ nhận 400. `POST /v1/embeddings` dùng được khi đã cài một model embedding trong LAN (mục 4.6). Có model thì nó nằm trong `GET /v1/models` với `kind` là `tts` hoặc `embedding`.

## 8. Phân tích nhạc

Năm model chạy trên máy trong LAN, gọi theo ba bước: gửi file, tạo job, hỏi kết quả.

```bash
# 1. Gửi file, nhận id (dùng được 24 giờ, cho bao nhiêu job cũng được)
curl -H "Authorization: Bearer $KEY" -H "Expect:" \
  --data-binary @bai-hat.mp3 "http://ai-hub.local:8131/v1/files?name=bai-hat.mp3"
# {"id": "1eb04d975871139a626b808d.mp3"}

# 2. Tạo job
curl http://ai-hub.local:8131/v1/jobs -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"muq-eval","file":"1eb04d975871139a626b808d.mp3"}'
# {"id": "db355835744b4828acc26d4fa7ac908f", "status": "queued", "state": "waiting", "ahead": 2, "wait_seconds": 8.4}

# 3. Hỏi lại mỗi 2 tới 5 giây cho tới khi status là completed hoặc failed
curl -H "Authorization: Bearer $KEY" http://ai-hub.local:8131/v1/jobs/db355835744b4828acc26d4fa7ac908f
```

```json
{"id":"db355835744b4828acc26d4fa7ac908f","status":"completed",
 "result":{"scores":{"MI":3.814,"TA":3.1498,"chunks":2,"per_chunk":{"MI":[3.7082,3.9198],"TA":[2.9334,3.3661]}},"seconds":1.128},
 "machine":"WORKER-PC","seconds":67.313}
```

Cả ba bước trong Python (`pip install requests`):

```python
import os, time, requests

HUB, KEY = "http://ai-hub.local:8131", "key-của-hub"
H = {"Authorization": f"Bearer {KEY}"}

def analyze(model, path, wait=1800, **settings):
    with open(path, "rb") as f:
        r = requests.post(f"{HUB}/v1/files", params={"name": os.path.basename(path)}, data=f, headers=H)
    r.raise_for_status()
    r = requests.post(f"{HUB}/v1/jobs", json={"model": model, "file": r.json()["id"], "input": settings}, headers=H)
    r.raise_for_status()
    job, end = r.json()["id"], time.time() + wait
    while time.time() < end:
        r = requests.get(f"{HUB}/v1/jobs/{job}", headers=H)
        r.raise_for_status()
        out = r.json()
        if out["status"] == "completed":
            return out["result"]
        if out["status"] == "failed":
            raise RuntimeError(out["error"])
        time.sleep(3)
    raise TimeoutError(job)

print(analyze("clap-mood", "bai-hat.mp3", labels=["piano ballad", "synth pop", "heavy metal"]))
```

**Gửi file: `POST /v1/files?name=<tên file>`**

- Thân yêu cầu là chính nội dung file, **không phải form**. Gửi bằng `curl -F` vẫn nhận 201, nhưng job sẽ hỏng.
- Trong `name` chỉ phần đuôi được dùng: `.wav .mp3 .flac .ogg .oga .opus .m4a .aac .aif .aiff .wma .mp4 .mov .mkv .webm`.
- Tối đa 200 MB. File bị xoá sau 24 giờ.
- WAV, MP3 và FLAC dùng được với cả năm model. M4A và file video chỉ dùng được với `clap-mood`, `muq-eval`, `moss-music`.

**Tạo job: `POST /v1/jobs`**

| Trường | Bắt buộc | Ghi chú |
|---|---|---|
| `model` | có | `audiobox`, `clap-mood`, `muq-eval`, `moss-music`, `music2emotion` |
| `file` | có, trừ khi gửi `input.audio_b64` | `id` từ bước gửi file |
| `input` | không | Tuỳ chọn của từng model. Tên trường viết sai bị bỏ qua mà không báo lỗi |
| `input.audio_b64` | không | Thay cho `file` khi âm thanh nhỏ (dưới khoảng 9 MB): nội dung file dạng base64 |
| `deadline_seconds` | không | Số nguyên 1 tới 86400. Sau ngần ấy giây mà job chưa bắt đầu thì bỏ: `failed` với `reason` là `expired` |

**Hỏi kết quả: `GET /v1/jobs/{id}`**

- `queued` nghĩa là đang chờ **hoặc** đang chạy. Kết quả được giữ 24 giờ.
- Job xong có `machine` (tên máy đã chạy), `machine_id` và header `X-AI-Machine` (mã máy, mục 3.4; máy bản cũ không có).
- Job hỏng vẫn trả HTTP 200, với `status` là `failed` và lý do trong `error`. Luôn đọc `status`.
- `seconds` ở ngoài gồm cả lúc nạp model, không gồm lúc xếp hàng. `result.seconds` chỉ là lúc model làm việc.
- Mỗi model làm một job mỗi lúc trên mỗi máy. Gửi lại là tạo job mới, nên đừng gửi lại khi job cũ còn `queued`.
- Máy đang chạy job mà tắt thì máy khác, hoặc chính nó khi bật lại, làm lại job đó, tối đa 3 lần.

**Còn chờ bao lâu.** Khi `status` là `queued`, câu trả lời lúc tạo và lúc hỏi có thêm:

| Trường | Nghĩa là |
|---|---|
| `state` | `waiting`: đang chờ; `running`: đang chạy |
| `ahead` | Số job và lời gọi đứng trước, tính cả cái đang chạy |
| `wait_seconds` | Ước tính số giây còn chờ, theo các lần chạy gần đây. `null` khi hub chưa đo được lần nào |

Cả ba là `null` khi model còn một máy chưa cập nhật bản mới: khi đó job vẫn chạy như trước, nhưng không huỷ và không đặt hạn chờ được (409 `not_supported`).

**Chia lượt: header `X-AI-Client`.** Mọi lời gọi tới một model trong LAN, kể cả `/v1/systemone`, đứng chung một hàng. Nhiều chương trình cùng chờ thì mỗi chương trình được một lượt, nên gửi 10 job một lúc không làm chương trình khác phải chờ cả 10. Hãy đặt cho phần mềm của bạn một tên cố định, ví dụ `X-AI-Client: cham-nhac` (chữ không dấu, số, `.`, `_`, `-`, tối đa 64 ký tự). Không có header này, hoặc tên không hợp lệ, thì hub chia theo địa chỉ máy gọi. Mỗi chương trình có tối đa 10 việc chờ cho một model, quá thì nhận 429 (`caller_full`).

**Huỷ job đang chờ: `DELETE /v1/jobs/{id}`**

```bash
curl -X DELETE -H "Authorization: Bearer $KEY" http://ai-hub.local:8131/v1/jobs/db355835744b4828acc26d4fa7ac908f
```

- 200: đã huỷ, job không bao giờ chạy. Từ đó job là `failed` với `reason` là `cancelled`.
- 409: không huỷ được, `error.reason` nói vì sao: `already_running` (job chạy tiếp), `already_done`, `not_supported`.
- 404: không có job này, hoặc đã quá 24 giờ.

**Xem cả hàng: `GET /v1/queue`**

```json
{"data":[
  {"id":"db355835744b4828acc26d4fa7ac908f","model":"muq-eval","machine":"WORKER-PC","caller":"cham-nhac","state":"running","ahead":0,"wait_seconds":0.0,"seconds":12.4,"cancellable":false},
  {"id":"0b1f6a0c7a3e4c0f9d2b8e5a6c7d8e9f","model":"muq-eval","machine":null,"caller":"192.168.1.20","state":"waiting","ahead":1,"wait_seconds":4.2,"seconds":3.0,"cancellable":true}]}
```

- Việc đang chạy đứng trước, rồi tới việc đang chờ theo thứ tự sẽ chạy. `ahead` đếm riêng cho từng model.
- `seconds`: đã chạy, hoặc đã chờ, bao lâu. `machine` là `null` khi chưa máy nào nhận.
- `cancellable`: huỷ được bằng `DELETE /v1/jobs/{id}`. Lời gọi thẳng (như `/v1/systemone`) có trong danh sách nhưng không huỷ được.
- Không có nội dung của việc. Job của model còn một máy bản cũ không có trong danh sách.

`reason` của một job `failed`, khi lỗi không phải do model: `cancelled`, `expired`, `machine_lost` (chạy 3 lần, lần nào máy cũng mất liên lạc), `lost` (hub mất job: gửi lại).

**Chọn model**

| Model | Trả lời câu hỏi | Nghe phần nào | Bài 3 phút, model đã nạp | Lần đầu (phải nạp) |
|---|---|---|---|---|
| `audiobox` | Âm thanh thu và phối tốt tới đâu? | Cả bài | 2 giây | 10 giây tới 1 phút |
| `clap-mood` | Trong các nhãn tôi đưa, nhãn nào hợp nhất? | 120 giây đầu | 1 giây | 10 giây tới 1,5 phút |
| `muq-eval` | Người nghe chuyên môn sẽ chấm mấy điểm? | 120 giây đầu | 3 giây | 10 giây tới 4 phút |
| `moss-music` | Hãy mô tả bài này (thể loại, nhịp, nhạc cụ, cấu trúc) | Cả bài, đã thử tới 8 phút | 30 giây tới 1 phút | 1 tới 6 phút |
| `music2emotion` | Bài này vui hay buồn, mạnh hay êm? | Cả bài | 3 giây | 20 giây tới 2 phút |

Điểm số dùng để **so các bài với nhau**, không phải điểm tuyệt đối. `muq-eval` và `music2emotion` dùng thành phần có giấy phép phi thương mại (CC BY-NC 4.0). `audiobox` yêu cầu ghi nguồn (CC BY 4.0).

### 8.1 `audiobox`: chất lượng âm thanh

Không có tuỳ chọn. `result.scores` có bốn số, thang khoảng 1 tới 10:

```json
{"scores":{"content_enjoyment":7.23,"content_usefulness":8.11,"production_complexity":4.5,"production_quality":8.33},"seconds":0.4}
```

`production_quality` là chất lượng kỹ thuật, `content_enjoyment` là độ dễ nghe, `content_usefulness` là mức dùng được làm chất liệu. `production_complexity` cao nghĩa là **nhiều lớp âm thanh**, không phải hay hơn.

### 8.2 `clap-mood`: chọn nhãn hợp nhất

| Tuỳ chọn trong `input` | Mặc định |
|---|---|
| `labels`: danh sách nhãn, nên viết tiếng Anh | 24 từ chỉ tâm trạng (calm, sad, happy, energetic...) |
| `template`: câu chứa `{label}` | `a {label} piece of music` |

```json
{"tags":[{"label":"synth pop","score":0.8161},{"label":"piano ballad","score":0.1696},{"label":"heavy metal","score":0.0143}],"top":"synth pop","chunks":2,"seconds_audio":16.0}
```

Điểm của các nhãn cộng lại bằng 1, nên luôn có một nhãn thắng dù không nhãn nào hợp. Chỉ so hai bài khi dùng cùng `labels` và `template`. `labels` phải là danh sách; gửi một chuỗi thì nó bị tách thành từng chữ cái.

### 8.3 `muq-eval`: điểm tổng thể

Không có tuỳ chọn. Dùng `result.scores.MI`: ấn tượng chung, thang 1 tới 5. `per_chunk.MI` là điểm từng đoạn 10 giây. Bỏ qua `TA`. Model được huấn luyện cho nhạc do AI tạo.

### 8.4 `moss-music`: hỏi bằng lời

| Tuỳ chọn trong `input` | Ghi chú |
|---|---|
| `prompt` | **Bắt buộc.** Viết tiếng Anh; hỏi tiếng Việt thì câu trả lời lẫn tiếng Trung |
| `max_new_tokens` | Mặc định 512. Hết mức thì câu trả lời bị cắt mà không báo |

```json
{"model":"moss-music","file":"1eb04d975871139a626b808d.mp3","input":{"prompt":"Describe this music: genre, mood, tempo in BPM, key and instruments.","max_new_tokens":1024}}
```

Câu trả lời nằm ở `result.text`. Mỗi lần hỏi cho câu trả lời khác nhau, và model có thể nói sai rất chắc chắn (nhịp, hợp âm). Đừng dùng số của nó như số đo.

### 8.5 `music2emotion`: cảm xúc

Không có tuỳ chọn.

```json
{"emotion":{"valence":7.89,"arousal":6.08,"predicted_moods":["energetic","fun","happy","upbeat"]},"seconds":21.665}
```

`valence`: 1 là buồn, 9 là vui. `arousal`: 1 là êm, 9 là mạnh. `predicted_moods` xếp theo bảng chữ cái, không theo mức độ, và có thể trống.

Bài được cắt thành đoạn 30 giây và các đoạn tính ngang nhau, kể cả đoạn cuối rất ngắn. Nên cắt bài về đúng bội số của 30 giây. Bài chỉ dài hơn bội số đó vài mili giây thì job hỏng với lỗi `Kernel size can't be greater than actual input size`.

## 9. Model D3

`POST /v1/systemone`. D3 đọc một nội dung (chữ, JSON, ảnh, video) rồi trả lời các câu hỏi của bạn bằng **xác suất**, không viết chữ. Hợp để phân loại, lọc và chấm điểm. Không cần key, và dữ liệu không ra khỏi mạng LAN. Câu trả lời có header `X-AI-Machine` (mã máy đã chạy, mục 3.4; máy bản cũ không có).

```bash
curl http://ai-hub.local:8131/v1/systemone -H "Content-Type: application/json" -d @- <<'EOF'
{
  "state": "Đơn hàng tới nơi bị vỡ. Khách còn hoá đơn và muốn đổi cái mới ngay hôm nay.",
  "questions": {
    "bo_phan": {"type": "choice", "instructions": "Bộ phận nào xử lý yêu cầu này?",
                "criteria": {"doi_tra": "Đổi hàng, hoàn tiền, hàng hỏng", "ky_thuat": "Cài đặt và lỗi khi sử dụng", "khac": "Không thuộc các mục trên"}},
    "con_hoa_don": {"type": "noul", "instructions": "Khách còn hoá đơn không?"},
    "do_gap": {"type": "score", "instructions": "Yêu cầu này gấp tới mức nào?", "criteria": ["Không gấp", "Trong tuần", "Trong hôm nay"]}
  }
}
EOF
```

```json
{"model":"d3-mini","answers":{
  "bo_phan":{"type":"choice","choice":"doi_tra","probabilities":{"doi_tra":0.8862,"ky_thuat":0.0005,"khac":0.1132},"confidence":0.6743},
  "con_hoa_don":{"type":"noul","noul":0.9984},
  "do_gap":{"type":"score","score":1.9867,"probabilities":{"0":0.0042,"1":0.0048,"2":0.9909},"confidence":0.9473,
            "legend":{"0":"Không gấp","1":"Trong tuần","2":"Trong hôm nay"}}},
 "usage":{"input_tokens":368,"output_tokens":0}}
```

**Ba kiểu câu hỏi**

| `type` | `criteria` | Đọc kết quả |
|---|---|---|
| `choice`: chọn một | Bắt buộc. Object `{"tên": "mô tả"}`, tối đa 255 lựa chọn | `choice` là lựa chọn có xác suất cao nhất, `probabilities` là của tất cả |
| `noul`: có hay không | Không cần. Muốn nói rõ hơn thì gửi `{"true": "...", "false": "..."}` | `noul`: 0 là chắc chắn không, 1 là chắc chắn có |
| `score`: chấm theo bậc | Bắt buộc. Danh sách 2 tới 10 bậc, bậc thấp trước | `score` là trung bình theo xác suất, từ 0 tới số bậc trừ 1 |

**Trường của yêu cầu**

| Trường | Bắt buộc | Ghi chú |
|---|---|---|
| `questions` | có | Object `{"tên câu hỏi": {...}}`, không phải danh sách. Kết quả trả về theo đúng các tên đó |
| `questions.*.instructions` | nên có | Câu hỏi. Viết sai tên trường này thì **không báo lỗi**, và câu trả lời vô nghĩa |
| `state` | không | Nội dung cần đọc: chuỗi hoặc JSON bất kỳ |
| `images` | không | Danh sách data URL PNG, JPEG, WebP. Mỗi ảnh tối đa 8 MB và 16 megapixel |
| `videos` | không | Danh sách data URL `video/mp4`, `video/webm`, `video/quicktime` (.mov), `video/x-matroska` (.mkv). Mỗi video tối đa 32 MB và 5 phút |

Trường `model` được nhận nhưng bị bỏ qua; trường khác ở ngoài cùng (như `temperature`) bị từ chối. Ví dụ có ảnh, bằng Python:

```python
import base64, requests

def data_url(path, mime):
    with open(path, "rb") as f:
        return f"data:{mime};base64," + base64.b64encode(f.read()).decode()

r = requests.post("http://ai-hub.local:8131/v1/systemone", timeout=300, json={
    "images": [data_url("anh.png", "image/png")],
    "questions": {"co_chu": {"type": "noul", "instructions": "Trong ảnh có chữ đọc được không?"}},
})
if not r.ok:
    raise RuntimeError(f"{r.status_code} {r.text}")
print(r.json()["answers"]["co_chu"]["noul"])
```

**Dùng cho đúng**

- D3 buộc phải chọn một trong các lựa chọn bạn đưa. Thêm một lựa chọn "khác" khi có thể không cái nào đúng.
- Để quyết định, so `noul` hoặc `probabilities` với một ngưỡng bạn đã thử trên dữ liệu của mình. `confidence` chỉ cho biết xác suất dồn vào một chỗ hay trải đều, không phải khả năng đúng.
- Gửi đúng phần cần xét. Văn bản dài và nhiều phần thừa làm câu trả lời kém đi.
- Ảnh lớn bị thu về khoảng nửa megapixel, nên hãy cắt phần cần xem. Video được đọc tối đa 32 khung hình cho cả đoạn, không nghe tiếng.
- Cùng một yêu cầu luôn cho cùng kết quả, gửi lại an toàn.

**Yêu cầu sai** nhận mã 422, và `error` nói rõ sai ở đâu. Một câu hỏi sai thì cả yêu cầu bị từ chối:

```json
{"error":"HTTPError: HTTP Error 422: {\"detail\":{\"invalid_questions\":{\"do_gap\":\"unsupported question type 'rate' (choice, noul or score)\"}}}"}
```

**Thời gian**

- D3 tự tắt sau 10 phút không dùng để nhả VRAM. Yêu cầu kế tiếp tự bật lại và chờ từ 30 giây tới 2 phút. Sau đó mỗi yêu cầu mất khoảng 1 giây với chữ, 1,5 tới 5 giây với ảnh hoặc video.
- Mỗi chương trình có tối đa 10 yêu cầu chờ, mọi chương trình cộng lại tối đa 100; quá thì nhận 429 ngay: chờ số giây trong `Retry-After` rồi gửi lại. Khi một máy có D3 còn chạy bản cũ thì cả mạng chỉ gửi được 3 yêu cầu cùng lúc.
- Yêu cầu đứng chung hàng với các job của D3 và được chia lượt theo `X-AI-Client` (mục 8). Quá 900 giây chưa tới lượt thì nhận 504 và yêu cầu không chạy nữa.
- D3 chưa bật thì phải chờ job đang chạy của model khác trên máy đó xong, vì D3 cần cả card.
- Ngắt kết nối không huỷ được yêu cầu, chỗ đó vẫn bị giữ tới khi D3 làm xong. Đặt thời gian chờ ít nhất 300 giây.
- D3 làm một yêu cầu quá 10 phút thì bạn nhận lỗi 502, còn yêu cầu sau vẫn phải chờ D3 làm xong yêu cầu đó.

**Chạy hàng loạt:** xếp hàng bằng `POST /v1/jobs` (cần key), rồi hỏi `GET /v1/jobs/{id}` như mục 8. Kết quả nằm trong `result`.

```json
{"model":"d3","action":"systemone","input":{"state":"Xin chào","questions":{"chao":{"type":"noul","instructions":"Đây có phải lời chào không?"}}}}
```

Cách này không nhận `file`: ảnh và video vẫn là data URL bên trong `input`, tổng cộng tối đa 12 MB.

## 10. Lỗi và cách xử lý

Hầu hết lỗi có dạng:

```json
{"error":{"message":"bad or missing router key: see GET /docs","type":"router_error","code":401}}
```

`type` là `router_error` nghĩa là hub tự trả lời. Giá trị khác là lỗi của dịch vụ phía sau, được chuyển nguyên văn. Riêng `/v1/systemone` và `/health` trả `{"error":"<chuỗi>"}`. Lỗi của `/v1/machines`, `/v1/admin/...`, của model trong LAN (mục 4.6), của Flow do hub làm và lỗi 403 có thêm `reason` (mã ngắn) và `details`.

| Mã | Thường là do | Việc nên làm |
|---|---|---|
| 400 | JSON hỏng, thiếu `model`, tuỳ chọn không hợp lệ, hoặc Flow từ chối nội dung | Sửa yêu cầu, đừng gửi lại y nguyên |
| 401 | Thiếu key hoặc sai key | Kiểm lại key và chữ `Bearer` |
| 402 | Tài khoản Google Flow hết credit | Chờ chủ hub nạp, hoặc đổi model |
| 403 | Gọi từ địa chỉ ngoài máy chủ, LAN và Tailscale (`not_local_network`) | Gọi qua LAN hoặc Tailscale |
| 403 | Trang web khác gọi `/v1/systemone` hoặc `/v1/login` từ trình duyệt (`foreign_origin`) | Gọi từ chương trình hoặc máy chủ của bạn, không gọi thẳng từ trang web |
| 404 | Sai đường dẫn, sai phương thức, thừa dấu `/` ở cuối, tác vụ hoặc file đã hết hạn, hoặc tên model không có tiền tố | So với mục 3; lấy `id` từ `GET /v1/models` |
| 409 | `Idempotency-Key` đã dùng cho một nội dung khác; hoặc job không huỷ được, không đặt hạn chờ được (mục 8) | Đổi key; với job thì đọc `reason` |
| 411 | Gửi theo kiểu chunked, thiếu `Content-Length` | Đọc hết nội dung vào bộ nhớ rồi gửi, hoặc truyền file để thư viện tự biết kích thước |
| 413 | Vượt giới hạn dung lượng (mục 11) | Gửi file nhỏ hơn, hoặc dùng `/v1/files` |
| 422 | Trường thiếu hoặc sai kiểu; JSON gửi mà thiếu `Content-Type: application/json` | Đọc `message` |
| 429 | Đang bận hoặc hàng chờ đầy | Chờ số giây trong `Retry-After` (không có thì 30 giây) rồi gửi lại |
| 502 | Dịch vụ phía sau lỗi, hoặc Muse từ chối nội dung | Đọc `message`. Bị từ chối nội dung thì sửa câu lệnh; lỗi khác thì thử lại một, hai lần, trừ `flow-*` (mục 5) |
| 503 | Dịch vụ, hub hoặc máy chạy model đang tắt. Cũng có thể do **viết sai tên model**: với `/v1/jobs`, và với `cx/*` (khi đó `message` có `model_not_found` và `Retry-After` dài khoảng 30 phút: đừng thử lại) | So tên với `GET /v1/models`; đúng rồi thì thử lại sau 10 tới 30 giây, tối đa vài lần |
| 504 | Quá 900 giây không có trả lời | Đừng gửi lại ngay: việc cũ có thể vẫn đang chạy |
| 507 | Kho file của hub đầy | Chờ; file tự xoá sau 24 giờ |

Lỗi giữa chừng khi stream vẫn là HTTP 200: kết nối đóng mà chưa thấy `finish_reason` (hoặc sự kiện kết thúc) nghĩa là câu trả lời bị cắt.

## 11. Giới hạn

| Giới hạn | Giá trị |
|---|---|
| Thân yêu cầu chat, ảnh, video, chép lời, D3 | 150 MB |
| Một file gửi lên `/v1/files` | 200 MB |
| Tổng các file đang giữ | 10 GB |
| Thân của `POST /v1/jobs` | 12 MB |
| Việc đang chờ cho mỗi model, của một chương trình | 10 |
| Việc đang chờ cho mỗi model, của mọi chương trình | 100 (10 khi model còn một máy bản cũ) |
| Lần gửi file cùng lúc | 4 |
| Yêu cầu D3 cùng lúc, khi D3 còn một máy bản cũ | 3 |
| Thân yêu cầu tới model chat, embedding trong LAN | 32 MB |
| Chờ tới lượt của model chat, embedding trong LAN | 60 giây |
| Thời gian chờ một câu trả lời | 900 giây |
| Giữ file gửi lên và kết quả job | 24 giờ |
| Việc Flow đang chờ, của mọi chương trình | 10 |
| Giữ ảnh và video đã tạo | 3 ngày với Muse; không tự xoá với Flow do hub làm |

Thời gian chờ nên đặt trong phần mềm của bạn: chat 120 giây, tạo ảnh 600 giây, chép lời 300 giây, D3 300 giây (lần đầu phải khởi động model). Video và job nhạc trả lời ngay, nên chỉ cần 30 giây cho mỗi lần hỏi.

Đặc điểm kỹ thuật:

- HTTP/1.0, mỗi kết nối một yêu cầu, không HTTPS, không WebSocket, chỉ IPv4.
- Phản hồi được chuyển tiếp không có `Content-Length`: đọc tới khi kết nối đóng.
- Phần mềm im lặng quá 60 giây khi đang gửi hoặc đang nhận thì bị ngắt.
- `curl` tự đợi thêm 1 giây trước khi gửi thân lớn hơn 1 MB. Thêm `-H "Expect:"` để không phải đợi.
- Đường dẫn phân biệt chữ hoa, chữ thường.

## 12. Dành cho trợ lý AI và công cụ sinh code

- Bản văn bản của trang này: `GET /llms.txt` (hoặc `/docs.md`). Bản OpenAPI 3.1: `GET /openapi.json`. Cả ba không cần key.
- Khi viết phần mềm gọi hub:
    1. Đọc địa chỉ và key từ cấu hình hoặc biến môi trường. Không viết cứng, không ghi key ra log.
    2. Lấy `id` và `endpoint` từ `GET /v1/models`. Không tự đoán tên model.
    3. Gửi `Content-Type: application/json` với mọi thân JSON.
    4. Với tác vụ và job: đọc `status` trong thân, đặt hạn chờ của riêng bạn, không tạo lại khi việc cũ chưa kết thúc.
    5. Chỉ thử lại khi gặp 429, 502, 503, và có giới hạn số lần; không thử lại khi `message` có `model_not_found`.
- **`flow-image`, `flow-video` và `cx/*` dùng tài khoản thật của chủ hub.** Hỏi người dùng trước khi chạy hàng loạt.
- Những thứ không có, đừng thử: huỷ job đang chạy, liệt kê job đã xong hoặc file, `/v1/models/{tên}`, `/v1/completions`, `/v1/moderations`, API Files và Batches của OpenAI, đếm token.
