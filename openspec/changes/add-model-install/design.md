# Thiết kế

## Context

Hôm nay một model là một file trong `adapters/` cộng một thư mục `models/<tên>/` dựng tay. Năm adapter nhạc gần như giống nhau: mở tiến trình con, gửi một dòng JSON, đọc một dòng JSON, tắt khi rảnh. Worker đã có sẵn phần khó: hàng đợi theo tên model, chờ đủ VRAM, nhả model rảnh lâu nhất, ưu tiên máy đã nạp sẵn. NATS chia việc theo tên model, nên **model chỉ có trên máy A thì chỉ máy A nhận việc**: phần "khoá máy" đã có nền sẵn.

Còn thiếu: worker dựng danh sách model một lần lúc khởi động (`Worker.__init__`, `start`), nên chưa thêm bớt được khi đang chạy.

Mục nào ghi **(đã thử)** là đã chạy ngày 2026-12-26 trên NATS tạm hoặc gọi API thật. Mục ghi **(chưa thử)** có task thử trước khi viết tiếp.

## Goals / Non-Goals

**Goals:** một cơ chế chung cho mọi loại model; trạng thái sống qua việc khởi động lại; không chạy code chưa ai đọc.

**Non-Goals:** xem `proposal.md`.

## Decisions

### 1. Hai kho: "muốn gì" và "đang có gì"
Kho bền `AIMODELS` trong NATS (`history=1`, không hết hạn). Router tạo kho lúc khởi động nếu chưa có.

| Khoá | Ai ghi | Nội dung |
|---|---|---|
| `want.<tên>` | chỉ router | model nào, bản nào, ở máy nào |
| `have.<machine_id>.<tên>` | chỉ worker của máy đó | trạng thái, tiến độ, lỗi, VRAM đo được |

`<tên>` khớp `[a-z0-9][a-z0-9-]{0,47}`. `<machine_id>` là 32 ký tự hex (đợt 1, mục 12); không dùng tên máy vì khoá NATS không nhận dấu tiếng Việt và khoảng trắng.

Worker theo dõi `want.*` và đối chiếu lại toàn bộ lúc khởi động, khi nối lại, và mỗi 60 giây. Có máy mình mà chưa đủ thì cài; có lệnh gỡ thì gỡ. Máy tắt lúc ra lệnh thì khi bật lên tự làm. Đây là vòng đối chiếu, không phải chuỗi lệnh.
Đã cân nhắc: gửi lệnh "cài đi" qua NATS. Bỏ, vì máy đang tắt sẽ lỡ lệnh.

### 2. Lệnh nêu rõ hub, máy và lần cài; mất kho không làm mất model
Máy đã ghép là máy được tin (đợt 1, mục 10), nên lệnh không cần chữ ký. Thứ phải chặn là **nhầm**: nhầm hub, nhầm máy, nhầm lần cài, lệnh cũ tới sau. Vì vậy mỗi lệnh mang đủ mã để worker tự đối chiếu.

Giá trị của `want.<tên>`:

```json
{"v": 1, "hub_id": "<16 hex>", "name": "qwen3-8b-q4-k-m", "rev": 1798300000000, "install_id": "<32 hex>", "created": 1798300000000,
 "deleted": false, "kind": "chat", "runner": "llama", "recipe": null,
 "repo": "Qwen/Qwen3-8B-GGUF", "commit": "<40 hex>",
 "files": [{"path": "Qwen3-8B-Q4_K_M.gguf", "bytes": 5027783488, "sha256": "<64 hex>"}],
 "main": "Qwen3-8B-Q4_K_M.gguf", "mmproj": null, "context": 8192, "vram_mb": 6447,
 "license": "apache-2.0", "author": "Qwen",
 "machines": [{"id": "<32 hex>", "name": "PC-A"}], "next": null}
```

| Trường | Giá trị |
|---|---|
| `hub_id` | mã hub ra lệnh (đợt 1, mục 12) |
| `rev` | `max(giờ mili giây, rev cũ + 1)`; tăng ở mọi lần ghi |
| `install_id` | mới ở mỗi lần cài; giữ nguyên khi chuyển máy hay thử lại |
| `kind` | `chat`, `embedding`, `local` (gọi qua `/v1/jobs`) |
| `runner` | `llama` hoặc `recipe`; `recipe` là tên thư mục trong `recipes/` |
| `next` | máy đang chuẩn bị nhận model khi chuyển, hoặc `null` |

Worker **bỏ qua** lệnh khi: `hub_id` không phải hub nó đã ghép; `name` khác khoá; `rev` nhỏ hơn bản đã lưu trên đĩa; trường nào sai kiểu hay sai mẫu; `context` ngoài 512–262144; đường dẫn file vi phạm mục 6. Lệnh không bao giờ chứa URL, câu lệnh hay tham số tự do. Công thức lấy từ `recipes/` trên chính máy đó.

**Khi nào được xoá file:** chỉ khi có lệnh hợp lệ, thư mục trên đĩa ghi **cùng `hub_id`** với lệnh và **đúng `machine_id` của máy này**, `rev` không thấp hơn bản đã lưu, và thuộc một trong ba trường hợp: `deleted: true`; `machines` và `next` đều không chứa máy này; hoặc `install_id` khác với thư mục trên đĩa (model đã bị gỡ rồi cài lại trong lúc máy tắt, khi đó chỉ xoá thư mục của `install_id` cũ). Khoá biến mất, kho biến mất hay không đọc được **không bao giờ** dẫn tới xoá. Thư mục của hub khác hay máy khác thì để yên và không báo là có; màn hình "Máy này" liệt kê nó kèm dung lượng để chủ máy tự xoá. Gỡ model vì thế là ghi `deleted: true`, không xoá khoá.

**Kho tự lành:** bản gốc của mọi lệnh, **kể cả lệnh gỡ**, nằm ở `~/.nats-lan/models.json` trên máy chủ, thay file một lần. NATS chỉ là đường đưa lệnh tới các máy.
- Mỗi thay đổi: router ghi `models.json` trước, rồi ghi `want`, rồi mới trả 202.
- Lúc khởi động, khi nối lại NATS, và khi thấy khoá `want` bị mất, không đọc được hoặc khác bản gốc: router ghi lại từ `models.json`. Nếu `want` hợp lệ, đúng `hub_id` và có `rev` cao hơn (vừa khôi phục máy chủ từ bản sao cũ) thì lấy bản đó vào `models.json`.
- `models.json` và token Hugging Face nằm trong bản sao gửi cho các máy đã ghép (đợt 1, mục 18). Máy chủ mới có thể cầm bản sao cũ, nên khi `have` báo một `rev` cao hơn bản gốc, router hỏi máy đó lệnh đã lưu trên đĩa và nhận lệnh ấy nếu đúng `hub_id`. Model có trên đĩa mà không có lệnh nào thì không bao giờ bị xoá.
- Worker không bao giờ ghi `want`. Nếu để worker ghi lại bản của nó, một máy tắt lúc gỡ sẽ làm model đã gỡ sống lại.
- Mất cả hai: không máy nào xoá gì, model đang có vẫn chạy trên từng máy nhưng hub không thấy; người dùng cài lại cùng model để nhận lại.

Máy nối bằng `AI_HUB_URL`, không có `hub-cert.pem`, thì không biết `hub_id`, nên không báo `install-v1`, gửi `pair_again: true` trong nhịp báo, và hiện lý do `pair_again` (xét trước `old_worker`). Worker đã có sẵn bộ chạy thì báo thêm `llama` trong `features`, để hub không tính 2 GB ổ đĩa cho nó nữa.

### 3. Trạng thái trên từng máy
`have`: `{"v":1, "name", "install_id", "rev", "state", "bytes_done", "bytes_total", "runner_bytes", "vram_mb", "error": null | {"code", "message"}, "ts"}`. `runner_bytes` là phần của `bytes_total` dành cho bộ chạy, tải trước file model. Tiến độ ghi tối đa mỗi giây một lần.

| Trạng thái | Nghĩa | Sang tiếp |
|---|---|---|
| `pending` | đã nhận lệnh, chờ tới lượt | `downloading` |
| `downloading` | đang tải model hoặc bộ chạy (`llama-server`) | `preparing`, `failed` |
| `preparing` | đang băm, giải nén, dựng môi trường | `testing`, `failed` |
| `testing` | đang chạy thử một yêu cầu | `ready`, `failed` |
| `ready` | dùng được | `removing` |
| `failed` | dừng, có `error` | `pending` khi người dùng bấm thử lại |
| `removing` | thôi nhận việc, chờ việc đang chạy, xoá file | xoá khoá `have` |

`error.code`: `disk_full`, `network`, `hash_mismatch`, `gated`, `gone` (file không còn trên Hugging Face), `unsafe_file`, `tool`, `env`, `load_failed`, `out_of_memory`, `test_failed`. `network` tự thử lại sau 10, 30, 60 rồi 300 giây và chỉ thành `failed` sau 1 giờ không tiến triển; bị chuyển hướng ra ngoài Hugging Face cũng là `network`, vì trang đăng nhập Wi-Fi hay làm vậy. Các lỗi khác chờ người dùng.

`have.rev` là `rev` của lệnh mà worker **đã xử lý xong phần đọc và sắp việc**. Router bỏ qua `have` có `install_id` khác `want`. Worker lúc khởi động xoá các khoá `have` của chính nó mà không còn lệnh tương ứng.

**Máy tắt ở bất kỳ bước nào** thì khi bật lại làm tiếp từ thứ thấy trên đĩa:

| Trên đĩa có | Làm gì |
|---|---|
| `<file>.part` | tải tiếp từ byte cuối |
| file đủ, chưa có dấu `.verified` | băm lại, rồi đi tiếp |
| môi trường chưa có dấu `.ok` | xoá, dựng lại |
| đủ hết nhưng chưa từng `ready` | chạy thử lại |
| từng `ready` với đúng `install_id` | `ready` ngay, không thử lại |

Một máy cài lần lượt từng model, theo `created`. Model đang chạy vẫn phục vụ; bước `testing` theo luật VRAM như mọi lần nạp khác.

### 4. Đọc link và chọn cách chạy (`hub/hf.py`)
**Nhận:** `owner/name`; `https://huggingface.co/owner/name` có thể kèm `/tree/<nhánh>` hoặc `/blob|resolve/<nhánh>/<file>`. Mọi dạng khác trả `bad_source`. Hub chỉ tách ra tên repo, nhánh và tên file rồi **tự dựng** URL; không bao giờ mở URL người dùng dán.

**Đọc:** `GET https://huggingface.co/api/models/<repo>/revision/<nhánh>?blobs=true`. Trường dùng: `sha`, `gated`, `pipeline_tag`, `cardData.license`, `gguf.architecture`, `gguf.context_length`, `siblings[].{rfilename,size,lfs.sha256}`. Hugging Face trả **401** cho cả repo không tồn tại lẫn repo riêng tư (đã thử), nên câu báo lỗi nêu cả hai.

**Chọn, theo thứ tự:**
1. Repo có trong một `recipe.json` → `recipe`.
2. Có file `.gguf` → `llama`.
3. Là model ngôn ngữ dạng gốc → tìm bản GGUF bằng `GET /api/models?filter=base_model:quantized:<repo>&filter=gguf&sort=downloads&limit=10`. Thiếu `filter=gguf` thì kết quả lẫn AWQ, MLX, FP8 (đã thử).
4. Còn lại → `unsupported`: `needs_code` (repo có `auto_map` hoặc file `.py` cần cho việc nạp) hoặc `unknown_type`.

**File GGUF:**
- Bỏ file `mmproj*` và `imatrix*` khỏi danh sách bản nén. Có `mmproj*` thì ghép kèm: lấy bản F16, không có thì bản nhỏ nhất.
- Bản chia nhiều phần `-00001-of-000NN` là **một** lựa chọn; cần đủ mọi phần; `main` là phần đầu. Thiếu phần thì ẩn lựa chọn đó.
- File không có `lfs.sha256` thì không cài được.
- Chọn sẵn: bản lớn nhất vừa ít nhất một máy có GPU, bỏ qua F16, BF16, F32. Chỉ vừa máy CPU thì chọn `Q4_K_M`, không có thì bản nhỏ nhất. Link trỏ tới một file thì chọn đúng file đó.

**`kind`:** `embedding` khi `pipeline_tag` là `feature-extraction` hoặc `sentence-similarity`, hoặc kiến trúc thuộc họ `bert`; còn lại là `chat`.

**Giấy phép:** không ghi → cảnh báo `missing`. Mã giấy phép có `nc` là một phần riêng (`cc-by-nc-4.0`), hoặc công thức ghi `commercial: false` → `non_commercial`. `other` và các giấy phép riêng → `custom`, kèm link trang model.

Kết quả đọc được nhớ 5 phút theo repo và commit, đủ để người dùng đổi bản nén mà không gọi lại.

### 5. Ước tính trước, đo sau
**GGUF:** `vram_mb` = dung lượng các file + bộ nhớ ngữ cảnh + 500 MB cho phần tính toán.
Bộ nhớ ngữ cảnh = `context × số lớp × head_count_kv × (key_length + value_length) × 2` byte, lấy từ phần đầu file bằng HTTP Range từng đoạn 64 KiB, dừng ở khoá `tokenizer.*` đầu tiên (cả phần đầu có thể dài vài MB), tối đa 8 MB. Thiếu `key_length` thì dùng `embedding_length / head_count`. Thiếu khoá khác thì ước bằng 15% dung lượng file.
Ngữ cảnh mặc định là số nhỏ hơn giữa 8.192 và `gguf.context_length`; đổi được khi cài.

**Công thức:** số đã đo trong `recipe.json`.

Sau lần chạy thử, worker ghi số đo thật (VRAM trống trước trừ sau khi nạp và trả lời xong; Mac và CPU dùng bộ nhớ của tiến trình). Mọi quyết định sau dùng số lớn hơn giữa ước tính và số đo.

### 6. Tải file (tự viết bằng thư viện chuẩn, không dùng `huggingface_hub`)
`huggingface_hub` 2.8.0 không tải tiếp được sau khi khởi động lại và chỉ kiểm kích thước. Đường tải cần có chỉ là một GET:

- `GET https://huggingface.co/<repo>/resolve/<commit>/<file>`, ghi vào `<file>.part`; đang dở thì thêm `Range: bytes=<cỡ>-`. Máy chủ trả 200 thay vì 206 thì ghi lại từ đầu. Địa chỉ CDN có hạn dùng, nên mỗi lần thử lại đều xin lại từ `huggingface.co`.
- Chuyển hướng: file lớn luôn chuyển sang CDN như `us.aws.cdn.hf.co` (đã thử). Chỉ theo HTTPS tới `huggingface.co` hoặc tên miền kết thúc bằng `.hf.co`, tối đa 5 lần, kiểm ở **từng** lần.
- `Authorization` chỉ gửi tới đúng `huggingface.co`. `urllib` mặc định gửi tiếp header này sang CDN, nên phải tự xử lý chuyển hướng.
- Dừng khi nhận quá `bytes`. Đủ thì băm cả file; đúng thì đổi tên và ghi dấu, sai thì xoá và báo `hash_mismatch`.
- Kiểm ổ đĩa trước mỗi file và mỗi 1 GB: phải còn 10 GB sau khi tải xong. Thiếu thì `disk_full`, giữ phần đã tải.

**Đường dẫn file:** từ chối cả repo khi một file *cần tải* có: `..`, đường dẫn tuyệt đối, `\`, `:`, ký tự điều khiển, phần tên kết thúc bằng dấu chấm hay khoảng trắng, tên thiết bị Windows (`CON`, `NUL`, `COM1`…, kể cả có đuôi), hai tên chỉ khác hoa thường, hoặc dài quá 200 ký tự. Router kiểm lúc đọc link; worker kiểm lại.

**Trên đĩa:** `<thư mục model>/<tên>-<8 ký tự đầu của install_id>-<8 ký tự đầu của machine_id>/`, có `.aihub.json` chứa bản lệnh (có `hub_id`) và `machine_id` của máy đã tải. Có mã máy trong tên và trong file dấu vì hai máy có thể trỏ chung một thư mục model trên ổ mạng. Mỗi lần cài một thư mục riêng, nên bản cũ và bản mới cùng tên không lẫn file. Gỡ chỉ xoá đúng thư mục con trực tiếp có file dấu này, và không đi theo symlink hay junction. Bộ nhớ đệm của `uv` đặt ở `<thư mục model>/.uv-cache` để các môi trường PyTorch dùng chung file.

**Model cần xin quyền:** token Hugging Face nhập **một lần** trên trang, từ máy nào cũng được (`PUT /v1/admin/hf-token`), lưu ở `~/.nats-lan/hf-token.txt` trên máy chủ. Máy cần tải thì hỏi router ở `ai.hub.hf-token` ngay trước lúc tải, chỉ giữ trong bộ nhớ; đường NATS đã mã hoá TLS. Token không nằm trong nhật ký, và không API nào trả nó ra, chỉ trả có hay chưa. Hub cũng dùng token này khi đọc link, nên biết ngay tài khoản đã được cấp quyền chưa. Thiếu token hoặc chưa được cấp thì `gated`.

### 7. Chọn máy (`hub/placement.py`)
Hàm thuần, không gọi mạng: `(model, danh sách máy, danh sách want) → bảng kết luận`.

Loại máy theo thứ tự, mỗi máy nêu lý do đầu tiên gặp phải:

| `reason` | Khi nào |
|---|---|
| `offline` | im quá 30 giây |
| `old_worker` | không báo `install-v1` |
| `pair_again` | máy không biết `hub_id` |
| `duplicate_machine` | hai máy đang dùng chung một mã (đợt 1, mục 12) |
| `installs_off` | chủ máy tắt nhận lệnh |
| `gpu_type` | công thức không chạy trên loại GPU này |
| `vram` | GPU: tổng VRAM < cần + 500 MB. CPU: 50% RAM < cần + 500 MB |
| `disk` | ổ đĩa trống < phần phải tải + 10 GB (cộng 2 GB nếu chưa có bộ chạy) |

**Máy không có GPU** đủ điều kiện cho GGUF, và cho công thức có ghi `cpu`. Tự chọn chỉ dùng máy CPU khi không máy GPU nào đủ, và trang ghi "Chạy bằng CPU, chậm hơn nhiều".

Trong các máy đủ điều kiện, chọn tỉ lệ (tổng `vram_mb` của model đã gán, tính cả `next` ÷ bộ nhớ dùng được) thấp nhất; bằng nhau thì ổ đĩa trống nhiều hơn; vẫn bằng thì `machine_id` nhỏ hơn. Dùng VRAM **tổng**, vì lúc bấm cài máy có thể đang bận việc khác.

Router xử lý các lệnh thay đổi model **lần lượt** (một khoá), nên hai lần cài cùng lúc không cùng nhắm vào chỗ trống của một máy.

### 8. Ba cách chạy, một giao diện (`hub/runner.py`)
Lớp `Served` thay cho năm adapter nhạc: `state()`, `load()`, `run()`, `unload()`, `vram_mb`, `actions`, `device`. Lo tiến trình con, hạn giờ, tắt sau 10 phút rảnh. Hai kiểu con:

**`llama`**
```text
llama-server --model <main> [--mmproj <file>] --alias <tên> --host 127.0.0.1 --port <cổng>
  --ctx-size <context> --parallel 1 --n-gpu-layers all|0 --fit off --offline --no-ui --no-slots [--embeddings]
```
- `--fit off`: để mặc định thì nó tự đẩy bớt lớp sang CPU mà không báo, làm sai luật VRAM.
- Key ngẫu nhiên mỗi lần chạy, truyền bằng biến `LLAMA_API_KEY`, không nằm trên dòng lệnh.
- Môi trường dựng từ danh sách cho phép; mọi `LLAMA_*` có sẵn bị bỏ, vì chúng bật được tính năng nguy hiểm như `--tools`. Không truyền `PATH`; trên Windows chỉ cần `SystemRoot` và key (đã thử).
- Không bao giờ dùng `--media-path`, `--props`, `--metrics`, `--tools`, `--agent`, `--slot-save-path`, `--connect` (mở đường hầm ra ngoài).
- Hub tự chọn một cổng trống trước mỗi lần chạy và không bao giờ đọc số cổng từ nhật ký: file model in chữ của nó ra cùng chỗ, nên có thể giả dòng này để hướng câu chat sang cổng khác (tìm ra khi rà bảo mật 6.1).
- Sẵn sàng khi có dòng `listening on http://127.0.0.1:<cổng>` với đúng cổng đó; dòng này chỉ in sau khi nạp xong. Thoát trước đó là `load_failed`, kèm 20 dòng cuối đã bỏ đường dẫn. Hạn nạp 10 phút.
- Chạy thử: `chat` hỏi một câu, `max_tokens: 8`; `embedding` một câu. Trả về 200 và có nội dung là đạt.
- Nhả VRAM bằng cách kết thúc tiến trình.
- Riêng worker chết thì `llama-server` vẫn sống trên Windows (đã thử). Vì vậy worker trên Windows gắn mỗi tiến trình model vào một Job Object `KILL_ON_JOB_CLOSE` do chính nó giữ; trên Mac, `--guard` của worker dọn cả nhóm khi worker thoát (đợt 1, mục 5).
- Windows: `ensure()` chép ba DLL của VC++ (`msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`) từ gói cài vào cạnh `llama-server.exe`.

**`recipe`**: `recipes/<tên>/` gồm `recipe.json`, `serve.py`, `requirements.lock`. Giao thức JSON từng dòng như hiện nay, thêm dòng đầu bắt buộc `{"ready": true, "device": "cuda"}`.
```json
{"v": 1, "name": "muq-eval", "title": "MuQ-Eval", "repo": "…", "commit": "…", "kind": "local",
 "files": [{"repo": "…", "commit": "…", "path": "…", "bytes": 0, "sha256": "…"}],
 "code": {"url": "https://github.com/…/archive/<commit>.zip", "sha256": "…"},
 "python": "3.12", "gpu": ["cuda"], "vram_mb": 0, "actions": ["score"], "tools": ["ffmpeg"],
 "license": "…", "commercial": false, "test": {"action": "score", "input": {}, "file": "test.wav"}}
```
- Môi trường: `uv venv`, rồi `uv pip install --require-hashes --no-build -r requirements.lock`. Gói nào không có wheel thì nêu tên trong công thức và chỉ gói đó được build.
- File pickle nạp bằng `weights_only=True`; không được thì công thức ghi rõ lý do.
- `serve.py` chạy với `HF_HUB_OFFLINE=1` và không thấy token nào.
- `gpu` chỉ ghi loại đã chạy thật. `moss-music` và `muq-eval` hiện viết riêng cho CUDA. Ba model nhạc còn lại chỉ thêm `metal` hoặc `cpu` sau khi thử trên Mac.

Đợt 4 chỉ thêm công thức chung nhận tên repo làm tham số, không thêm cơ chế.

### 9. Thêm và bớt model khi worker đang chạy
Gom `sem`, `running`, `used`, `pulling`, các subscription và task của một model vào một đối tượng `Slot`. `Worker` giữ `{khoá: Slot}`; khoá là `install_id` với model cài qua hub, là tên với adapter cũ. Hai hàm và một luật:
- `add(khoá, adapter)`: dựng đủ rồi mới subscribe và mở vòng nhận việc.
- `remove(khoá)`: dừng nhận việc và subscription, chờ việc đang chạy xong, `unload`, bỏ khỏi bảng.
- Vòng nhịp báo và `_idle` duyệt trên bản chụp danh sách, không duyệt thẳng bảng đang đổi.

Model cài qua hub dùng subject riêng theo `install_id`, không theo tên (hàng đợi và báo có việc: mục 16 thay hai dòng đầu):

| | Adapter cũ | Model cài qua hub |
|---|---|---|
| Hàng đợi | `ai.job.<tên>`, consumer `<tên>` | `ai.job.<install_id>`, consumer `<install_id>` |
| Báo có việc | không có | `ai.wake.<install_id>` |
| Chat, embedding | không có | `ai.http.<install_id>` |
| Gọi thẳng | `ai.<tên>.run` | không có |

Nhờ vậy việc của lần cài trước, và worker bản cũ còn giữ adapter cùng tên, không bao giờ chạm được vào lần cài mới. Stream `AIJOBS` đã nhận `ai.job.>` nên không phải đổi.

`--adapters` cũ vẫn chạy, dùng cùng đường `add`. Một tên vừa có trong `--adapters` vừa có trong `want` thì worker bản mới chỉ chạy bản của `want`, và ghi một dòng nhật ký. Nhịp báo của model cài qua hub thêm `install_id`; router bỏ qua nhịp báo cùng tên mà không đúng `install_id`.

Payload nhận qua NATS có `audio_path`, `images_obj` hoặc `videos_obj` do người gửi tự đặt thì bị từ chối ở worker cho model cài qua hub. Hiện chỉ router chặn.

### 10. Gỡ và chuyển máy
Phần hàng đợi ở đây (dọn stream, consumer, `ack_wait`) được mục 16 thay bằng phiếu trong `AIQUEUE`; các luật về lệnh và chuyển máy giữ nguyên.

**Gỡ:** router ghi lệnh `deleted: true`, rồi `purge_stream("AIJOBS", subject="ai.job.<install_id>")`, rồi xoá consumer `<install_id>` (đã thử lệnh dọn này: hàng đợi trống, việc của model khác còn nguyên). Tên dùng lại được ngay. Router chết giữa chừng thì lúc khởi động nó dọn mọi consumer có tên 32 ký tự hex mà không còn là `install_id` đang dùng; dọn lại nhiều lần vô hại.

Dấu `queued` trong `AIRESULTS` của model cài qua hub ghi thêm `model` và `install_id`. Hỏi kết quả một việc còn `queued` mà model đã gỡ hoặc `install_id` đã khác thì trả `failed` / `model_removed`. Nhờ vậy không cần đi đánh dấu từng việc.

**Chuyển từ A sang B:** tận dụng việc hai máy giữ **cùng một commit**, nên phục vụ trùng nhau vài giây là vô hại.
1. Router ghi `next = B`. A vẫn phục vụ. B tải và chạy thử nhưng **không nhận việc**.
2. Router ghi `machines = [B]`, `next = null` khi `have` của B là `ready`, đúng `install_id`, **`rev` bằng `rev` của lệnh chuyển này**, và B đang online. Thiếu điều kiện `rev` thì báo cáo cũ của B từ lần giữ model trước sẽ làm hub chuyển quá sớm.
3. B thấy mình trong `machines` thì mở đường nhận việc. A thấy mình không còn thì làm như gỡ, nhưng **không** xoá hàng đợi: việc đang chờ chạy ở B.

| Tình huống | Kết quả |
|---|---|
| B hỏng khi tải hoặc thử | `next` giữ nguyên, trang hiện lỗi của B, A phục vụ tiếp. Người dùng thử lại hoặc huỷ (chọn lại A) |
| A đang tắt | vẫn chuyển được; A tự xoá khi bật lại, vì đọc `want` trước khi nhận việc |
| B tắt sau bước 2 | model offline ở B, như mọi model khoá máy |
| Router khởi động lại giữa chừng | lúc lên, router xem lại mọi `want` có `next` |
| Gỡ khi đang chuyển | cả A và B đều xoá |

**Việc đang chạy mà máy chết:** consumer của model cài qua hub dùng `ack_wait` 60 giây và worker gọi `in_progress()` mỗi 20 giây, **bắt đầu ngay khi lấy được việc**, kể cả lúc còn chờ slot hay chờ nạp, cho tới khi ack (đã thử: việc dài không bị giao lần hai). Consumer cũ vẫn 3600 giây. Việc được giao lại mà đã có kết quả thì ack ngay, không chạy lại. Kết quả ghi bằng `update` theo revision của dấu `queued`, nên lần chạy muộn không đè kết quả đã có.

### 11. Chat và embedding đi thẳng tới máy giữ model
Subject `ai.http.<install_id>`, queue group `<install_id>`.

**Yêu cầu:** header NATS `v: 1`, `path`, `install`, và `obj` khi thân nằm trong Object Store; dữ liệu là thân JSON gốc. NATS chỉ chở được 1 MiB **tính cả header**, quá thì nó ngắt cả kết nối. Vì vậy thân trên 512 KiB (chat kèm ảnh) đi qua `AIFILES`, worker đọc xong thì xoá. Thân tối đa 32 MiB, quá thì 413.

**Trả lời**, tới hộp thư riêng của yêu cầu, mỗi khung có header `t` và `seq` tăng từ 1:

| `t` | Nội dung |
|---|---|
| `start` | `status`, `ctype` (chỉ `application/json` hoặc `text/event-stream`) |
| `data` | tối đa 512 KiB |
| `ping` | gửi dạng hỏi–đáp mỗi 2 giây, suốt từ lúc nhận yêu cầu, kể cả khi chờ chỗ và nạp model; router đáp `go` hoặc `stop` |
| `end` | hết |
| `error` | `code` và câu báo lỗi, chỉ khi chưa có `start` |

`ping` chạy trong một task riêng, không chờ việc nạp hay việc trả lời. Mỗi lần hỏi chờ tối đa 5 giây; hai lần liền không có đáp thì coi như `stop`. Một mình nó lo cả ba chuyện:
- **Khách bỏ đi:** luồng HTTP xem kết nối của khách ở mỗi `ping`; đã đóng thì đáp `stop`. Ghi vào kết nối lỗi thì cũng vậy.
- **Router chết:** ở `ping` kế tiếp (tối đa 2 giây) NATS báo "không ai nghe" (đã thử); worker dừng ngay, không đợi đủ hai lần.
- Router đáp `ping` ngay trong hàm nhận của NATS, không xếp sau các khung `data` đang chờ một khách chậm.
- **Worker chết:** router không nhận khung nào trong 10 giây thì kết thúc.

`stop` tới lúc nào thì làm việc tương ứng:

| Yêu cầu đang | Worker làm gì |
|---|---|
| chờ slot hoặc chờ chỗ | thôi chờ, không giữ gì |
| nạp model | bỏ yêu cầu, nhưng **để việc nạp chạy xong** rồi nhả khoá; model ở trạng thái rảnh và nhường chỗ được. Huỷ việc nạp thì một phần mềm có hạn chờ ngắn, cứ gọi lại, sẽ không bao giờ nạp xong được model |
| trả lời | đóng kết nối tới `llama-server`. Đang sinh chữ thì nó dừng trong khoảng 1 giây. Đang đọc đề thì chỉ dừng ở ranh giới lô kế tiếp (tới 2048 token), nên model lớn chạy CPU có thể mất nhiều giây; slot chỉ được coi là trống khi đã dừng thật (đã thử) |

Router giữ tối đa 8 MB chưa gửi được cho một khách chậm; quá thì `stop` và đóng. Thiếu một `seq` thì coi như hỏng. Hỏng **sau** `start` thì đóng kết nối, không gửi `[DONE]`, để khách biết câu trả lời chưa trọn.

**Worker tự kiểm**, không tin router: `path` là `/v1/chat/completions` hoặc `/v1/embeddings` và khớp `kind`; `install` khớp; thân là đối tượng JSON; mỗi phần nội dung là `text` hoặc `image_url` có `url` bắt đầu bằng `data:image/`. Khác đi thì 422 `remote_media_not_allowed` hoặc `bad_request`. Để nguyên thì `llama-server` tự tải URL công khai trên Internet, **kể cả khi có `--offline`** (đã thử); mặc định nó chỉ từ chối địa chỉ riêng và `file://`. Ảnh còn phải bắt đầu bằng đúng các byte đầu của PNG, JPEG, GIF hoặc WebP: nhãn `data:image/` không đủ, vì video gắn nhãn đó làm nó gọi `ffprobe` trong `PATH` (đã thử).

**Theo luật VRAM:** đường này lấy cùng `sem`, khoá nạp và phép `_room` với hàng đợi. Lệnh `ai.<tên>.run` cũ bỏ qua luật này; giữ nguyên cho adapter cũ, D3 và dòng lệnh.
- Model đã nạp: đánh dấu đang dùng **trước** lần `await` đầu tiên, để không ai nhả nó giữa chừng.
- Chưa nạp: giữ khoá nạp tới khi sẵn sàng. Kiểu `llama` nhả khoá ngay lúc đó, vì nó chiếm đủ bộ nhớ khi nạp. Kiểu `recipe` giữ khoá tới hết việc như hiện nay, vì bộ nhớ còn tăng khi chạy.
- Chờ slot hoặc chờ chỗ tối đa 60 giây, rồi 503 `busy` kèm `Retry-After: 10`. Thời gian nạp model không tính vào đây.

Mỗi model chạy một yêu cầu một lúc; yêu cầu sau xếp hàng trong 60 giây đó. Đủ cho một nhà; cần hơn thì tăng `--parallel` ở một đợt khác.

### 12. Tên model và đường đi
Router tìm tên (viết thường) trong `want` trước. Có thì đi theo `kind`; tên có trong hub mà gọi sai đường (ví dụ chat với model nhạc) thì 422 `wrong_endpoint` kèm đường đúng. Không có thì đi đúng luật cũ. Yêu cầu có thân không phải JSON vẫn đi như cũ; test hiện có khoá điều này cho `/v1/embeddings`.

Tên gợi ý: tên file bỏ `.gguf` và phần `-00001-of-…`, viết thường, ký tự khác `[a-z0-9]` thành `-`, gộp gạch liền nhau, cắt 48. Từ chối `name_taken` khi trùng model đang có trong `/v1/models` hoặc `want` chưa gỡ, `bad_name` khi sai mẫu hoặc bắt đầu bằng `muse-`, `flow-`.

`/v1/models` ghép `want` với nhịp báo:
- Chỉ hiện model đã từng `ready`. Đang cài hoặc hỏng thì chỉ có ở đường quản trị.
- Trường `kind` và `endpoint` theo `want`. Trang hiện tại tự đoán `kind` là `local` và sinh dòng trùng, nên `syncHub` trong `app.js` phải lấy `kind` từ `/v1/models`.
- Máy giữ model im lặng: `offline`, `reason: "no_heartbeat"`, kèm tên máy lấy từ `want`, kể cả ngay sau khi máy chủ khởi động lại.
- Model đã gỡ biến mất hẳn, không hiện thành offline.

### 13. API quản trị
Dùng key của hub, gọi được từ mọi máy; dạng lỗi theo đợt 1, mục 11.

**`POST /v1/admin/models/inspect`** `{"source", "context"?}` → 200, kể cả khi không chạy được:
```json
{"repo": "Qwen/Qwen3-8B-GGUF", "commit": "<40 hex>", "author": "Qwen", "runner": "llama", "kind": "chat",
 "unsupported": null, "gated": false, "license": {"id": "apache-2.0", "warning": null, "url": "…"},
 "suggested_name": "qwen3-8b-q4-k-m", "context": 8192, "context_max": 40960,
 "options": [{"file": "Qwen3-8B-Q4_K_M.gguf", "quant": "Q4_K_M", "download_bytes": 5027783488, "vram_mb": 6447,
   "selected": true, "suggested_machine": "<id>", "why": "…",
   "machines": [{"id": "…", "name": "PC-A", "eligible": false, "reason": "vram", "need_mb": 6947, "have_mb": 6144, "cpu": false}]}],
 "gguf_repos": []}
```
`why` là mã: `requested`, `only_eligible`, `least_assigned`, `most_free_disk`, `first_id`. Trang tự viết câu chữ.
`unsupported` là `{"reason": "needs_code|unknown_type|use_gguf", "type", "message"}`; `type` là loại model theo Hugging Face, `null` khi không rõ; `use_gguf` đi kèm `gguf_repos`. Kết luận từng máy nằm **trong từng bản nén**, vì mỗi bản cần VRAM khác nhau. `reason: "disk"` dùng `need_mb` và `have_mb` cho ổ đĩa.

**`POST /v1/admin/models`** `{"repo", "commit", "file"?, "name"?, "machine"?, "context"?}` → 202 với đối tượng model như dưới. `commit` bắt buộc và phải là bản đã xem. Router tự đọc lại thông tin đúng commit đó, không tin số liệu gửi lên. `machine` là `id`; bỏ trống là tự chọn.

**`GET /v1/admin/models`**
```json
{"hf_token": false,
 "models": [{"name", "rev", "repo", "commit", "kind", "runner", "license", "context", "vram_mb", "install_id",
  "machine": {"id", "name", "online"}, "state", "bytes_done", "bytes_total", "runner_bytes", "error",
  "move": null | {"machine": {"id", "name", "online"}, "state", "bytes_done", "bytes_total", "runner_bytes", "error"}}],
 "recipes": [{"name", "repo", "title", "license", "commercial", "vram_mb", "download_bytes", "installed": false}]}
```
Chưa có `have` thì `state` là `pending`.

**`PATCH /v1/admin/models/{tên}`** nhận `rev` và đúng một trong hai: `{"machine": "<id>"}` chuyển máy (chọn lại máy hiện tại là huỷ chuyển) hoặc `{"retry": true}` → 202. **`DELETE /v1/admin/models/{tên}?rev=<rev>`** → 202.

`rev` bắt buộc, là số người gọi đang nhìn thấy. Nhiều máy cùng quản lý được một hub, nên trang trên một máy có thể đã cũ: khác `rev` hiện tại thì trả 409 `changed` kèm đối tượng mới nhất, không làm gì. Trang tải lại và cho biết model vừa được đổi.

**`PUT /v1/admin/hf-token`** `{"token"}` → 204; **`DELETE`** → 204.

| Mã | `reason` |
|---|---|
| 404 | `no_such_model` |
| 409 | `changed`, `no_machine` (kèm bảng máy), `not_eligible` (kèm số cần và số có), `not_failed`; riêng "Quản lý bằng hub": `old_worker`, `jobs_waiting` |
| 422 | `bad_source`, `repo_not_found`, `unsupported`, `unsafe_file`, `bad_name`, `name_taken`, `bad_request` |
| 502 | `hf_unreachable`, `hf_rate_limited` |
| 503 | `hub_unreachable` |

**`POST /v1/admin/models/adopt`** `{"name"}` → 202: "Quản lý bằng hub" cho một adapter cũ, xem Migration Plan.

Chỉ có một router và nó làm lần lượt từng thay đổi: kiểm `rev` và ghi nằm trong cùng một khoá.

### 14. Bỏ khoảng chờ của hub
- **Kết nối NATS:** router chạy một vòng lặp asyncio trong luồng nền giữ một kết nối và các handle JetStream. Luồng HTTP gửi việc vào bằng `run_coroutine_threadsafe`. Mất NATS thì việc đang chờ bị huỷ sau 5 giây để trả 503 trong 6 giây.
- **Nhận việc** (mục 16 thay tín hiệu này bằng theo dõi kho): router phát `ai.wake.<install_id>` sau khi JetStream đã nhận việc; worker đang chờ thì tỉnh dậy và chạy đúng đoạn kiểm hiện có. Mất tín hiệu thì nhịp 1 giây cũ vẫn nhận được việc. Đo trên loopback, publish rồi hỏi rồi lấy việc mất trung vị 0,6 ms; qua LAN chưa đo.
- **Chờ nhường 1 tới 4 giây:** bỏ qua khi `want.<tên>` có đúng một máy và `next` là `null`. Model của adapter cũ giữ nguyên cách nhường.
- **Danh sách model:** phần của 9router nhớ 5 giây khi tốt, 30 giây khi hỏng. Phần Muse giữ nguyên cách nhớ hiện có và vẫn hỏi `/readyz` mỗi lần, vì ba test hiện có khoá hành vi đó. Phần của hub luôn đọc mới.

Đo lại bằng đúng phép đo ghi trong `hub-speed`. Không đạt mà nguyên nhân là Python thì đưa số ra để quyết định chuyển phần đó sang Rust.

### 15. Giao diện và câu chữ
Mỗi mục có đủ năm trạng thái. Mục Model hỏi `/v1/admin/models` mỗi 2 giây khi có việc đang cài, 10 giây khi không.

| Mục | Trống | Đang làm | Hỏng một phần | Không đọc được | Tốt |
|---|---|---|---|---|---|
| **Tổng quan** | "Hub đã chạy. Bước tiếp theo: cài model đầu tiên." [Cài model] | "Đang xem trạng thái máy…" | "PC-A mất liên lạc 3 phút." | "Không liên lạc được với AI Hub. Trang tự thử lại." | "Mọi thứ đang dùng được." |
| **Model** | "Chưa có model nào. Dán link Hugging Face vào ô trên." | "Đang tải 42% (2,1 / 5,0 GB) trên PC-A" | "Cài hỏng: ổ đĩa của PC-A còn thiếu 3 GB." [Thử lại] [Gỡ] | "Không đọc được danh sách. Đang hiện số lúc 10:32." | "Sẵn sàng trên PC-A." [Dùng thử] |
| **Dịch vụ** (đợt 3) | "Chưa bật dịch vụ nào." | "Đang cài, bước 2/4: tải…" | "Đang chạy, còn 1 việc: đăng nhập Google." | "Không bật được: cổng 20128 do chương trình X giữ." | "Đang chạy." |
| **Dùng thử** | "Chưa có model chat." [Cài model] | "Đang nạp model, lần đầu có thể lâu…" | "Model đang bận, thử lại sau 10 giây." | "PC-A đang tắt nên model này chưa dùng được." | "Đã trả lời xong." |

- Lần cài GGUF đầu tiên trên một máy phải tải thêm bộ chạy (tới 780 MB). Trang nói "Đang tải bộ chạy model" kèm phần trăm, tính vào `bytes_total`.
- Hộp xác nhận gỡ: "Gỡ qwen3-8b khỏi PC-A? Giải phóng 5,0 GB." Chuyển: "Chuyển qwen3-8b từ PC-A sang PC-B?" Nút mang tên việc, không phải "OK".
- Cạnh nút cài: tên tác giả, giấy phép, cảnh báo nếu có, và câu "Chỉ cài model từ nguồn bạn tin."
- Tên repo, giấy phép, lỗi và tên máy đến từ bên ngoài: chỉ hiện bằng `textContent`. Giữ CSP và luật cấm `innerHTML` hiện có. Trang không chứa địa chỉ `huggingface.co` cứng (test hiện có cấm); link lấy từ API.
- Mục "Dịch vụ" ẩn cho tới đợt 3.

### 16. Hàng chung, chia lượt (`hub/line.py`)
Trước khi có mục này: mỗi model một hàng vào trước ra trước, không thấy vị trí, không huỷ được; `ai.d3.run` chen trước hàng; D3 hết giờ thì chỗ được nhả dù D3 còn đang tính, nên việc sau chồng lên việc trước.

**Kho `AIQUEUE`** (KV, giữ 24 giờ). `<khoá>` là `install_id` với model cài qua hub, là tên với adapter cũ.

| Khoá | Nội dung |
|---|---|
| `t.<khoá>.<id>` | phiếu: `caller`, `state` (`waiting`, `running`), `machine`, `tries`, `seq`, `deadline`, `only` |
| `b.<id>` | thân việc, tách riêng để đọc cả hàng vẫn nhẹ |
| `turn.<khoá>` | `{caller: số thứ tự của lần bắt đầu gần nhất}` |

**Không dùng đồng hồ để xếp thứ tự.** Số thứ tự là revision của kho, chỉ tăng, chung cho mọi máy. `seq` của phiếu là revision lúc nó được tạo; khi nhận việc, máy ghi `seq` vào phiếu để việc quay lại giữ đúng chỗ.

**Luật chọn** (một hàm thuần, worker dùng để chọn, router dùng để tính `ahead`): với mỗi `caller` lấy việc chờ có `seq` nhỏ nhất; hạng là `max(lần bắt đầu gần nhất, seq)`; hạng nhỏ nhất chạy trước. Người gửi nhiều phải xếp sau lần vừa chạy của mình, người mới tới xếp theo lúc tới, nên không ai bị bỏ đói. `ahead` tính bằng cách chạy thử luật này, cộng số việc đang chạy.

**Nhận việc:** máy có chỗ trống, đã đủ bộ nhớ theo luật hiện có, thì chọn phiếu và ghi `running` theo revision; ghi hụt nghĩa là máy khác lấy trước, chọn lại. Máy theo dõi kho nên biết ngay việc mới; nhịp 1 giây vẫn giữ để phòng mất tín hiệu.

**Còn sống:** máy ghi lại phiếu đang chạy và phiếu gọi thẳng đang chờ của mình mỗi 30 giây. Máy khác thấy phiếu `running` không đổi revision trong 120 giây **theo đồng hồ chạy của chính nó, trên một kết nối không đứt** thì đưa về `waiting`; đã 3 lần thì ghi `failed` / `machine_lost`. Worker vừa bật thì trả ngay phiếu của lần chạy trước mang mã máy mình. Máy mất phiếu vào tay máy khác: kết quả tốt của nó vẫn được ghi nếu chưa có kết quả nào, lỗi của nó thì bỏ. Mã máy phải là duy nhất cho mỗi tiến trình phục vụ một model.

**Lời gọi thẳng** (`ai.<tên>.run`, `ai.http.<install_id>`): worker nhận được thì tự ghi một phiếu có `only` là mã máy mình, chờ tới lượt, xong thì xoá. Phiếu này không có thân và không được chạy lại ở máy khác. Người gọi bỏ đi hoặc quá hạn thì worker xoá phiếu. `health` không qua hàng.

**Người gọi:** router lấy `X-AI-Client` (`[A-Za-z0-9._-]`, tối đa 64 ký tự), không có hoặc sai mẫu thì địa chỉ nguồn, rồi gửi kèm theo mọi đường. `hub.cli` gửi `AI_HUB_CLIENT` hoặc tên máy, và hạn chờ của nó. Đây là để chia lượt, không phải để xác thực.

**Thứ tự ghi:** tạo là dấu `queued` trong `AIRESULTS`, rồi `b`, rồi `t`. Xong là kết quả, rồi xoá `t`, `b`. Huỷ là xoá `t` theo revision (hụt thì 409), rồi ghi kết quả `cancelled`. Hỏi một việc còn dấu mà không còn phiếu: chờ 1 giây rồi đọc lại kết quả một lần, vẫn không có thì `failed` / `lost`.

**Hạn chờ:** router quét mỗi giây, vì hạn tính bằng đồng hồ của máy chủ và các máy có thể lệch giờ. Router tắt thì hạn được xét khi nó bật lại. Hạn chỉ xét với việc chưa bắt đầu lần nào.

**Giới hạn chờ:** 10 việc mỗi chương trình và 100 việc mỗi model, tính cả lời gọi thẳng đang chờ; quá thì 429.

**D3 hết giờ:** adapter trả lỗi cho người gọi ở `D3_REQ_TIMEOUT` nhưng giữ kết nối trong luồng của nó; worker chỉ nhả chỗ khi luồng đó xong, tối đa một giờ. Worker bị tắt giữa chừng thì mất dấu này: chấp nhận.

**Cần cả card:** adapter khai `whole_card = True` (hiện chỉ `d3`, model không có số VRAM). Chưa nạp thì: giữ khoá nạp của card, chặn việc mới của model khác, chờ việc đang chạy xong, gỡ model rảnh, rồi nạp. Đã nạp thì chạy ngay.

**Ước tính:** nhịp báo thêm `queue: 2` và `run_seconds` là trung vị 20 lần chạy gần nhất. `wait_seconds = ahead × run_seconds / số máy đang phục vụ`.

**Sống chung với bản cũ:** router chỉ dùng `AIQUEUE` khi mọi máy đang phục vụ model đó báo `queue: 2`; không thì dùng `ai.job.<tên>` như cũ. Worker mới vẫn đọc `ai.job.<tên>`, coi cả hàng cũ là một chương trình trong luật chọn. Model cài qua hub luôn dùng `AIQUEUE`, nên `ai.job.<install_id>`, `ai.wake` và `ack_wait` 60 giây ở mục 9, 10, 14 được **thay bằng** mục này; gỡ model là xoá `t.<install_id>.*` cùng thân của chúng, chuyển máy thì phiếu ở nguyên và máy mới nhận.

| API | Thêm |
|---|---|
| `POST /v1/jobs` | nhận `deadline_seconds` (1 tới 86400; 409 `not_supported` khi model còn máy bản cũ); trả thêm `state`, `ahead`, `wait_seconds` |
| `GET /v1/jobs/{id}` | `state`, `ahead`, `wait_seconds` khi chưa xong |
| `DELETE /v1/jobs/{id}` | 200 đã huỷ; 409 `already_running` hoặc `already_done`; 409 `not_supported` khi việc nằm ở hàng cũ; 404 |
| `GET /v1/queue` | cần key; `{"data": [{"id", "model", "machine", "caller", "state", "ahead", "wait_seconds", "seconds", "cancellable"}]}`, việc đang chạy trước rồi theo thứ tự sẽ chạy; `seconds` là đã chạy hoặc đã chờ bao lâu; `cancellable` là `false` với lời gọi thẳng và việc đang chạy. Không có nội dung việc |

Nhịp báo model thêm `vram_mb` (số model khai, không có thì `null`); `/v1/models` đưa nó ra cho từng máy để trang vẽ khối.

`/v1/systemone` cũng theo giới hạn chờ này khi D3 dùng hàng mới; mức 3 lời gọi cùng lúc cho mọi chương trình chỉ còn với hàng cũ.

Hai file riêng để hai việc không sửa chung một file: `gateway/models_admin.py` (mục 13) và `hub/serve.py` (mục 11).

Chưa làm: mức ưu tiên, huỷ việc đang chạy, từ chối văn bản quá dài (phải đo trên D3 trước mới biết ngưỡng).

## Risks / Trade-offs

- [File GGUF độc khai thác lỗi của `llama-server`] → đã có lỗ hổng loại này được công bố trong năm. Ghim bản mới, xem lại thông báo bảo mật của llama.cpp trước mỗi lần phát hành, nêu tên tác giả trước khi cài. **Chưa cách ly tiến trình**: chấp nhận ở bản này và ghi trong README.
- [Máy đã ghép hoặc key bị chiếm] → người đó cài và xoá được model trên mọi máy. Chấp nhận theo lựa chọn của chủ sản phẩm (đợt 1, mục 10). Vẫn không chạy được code tuỳ ý qua đường này: lệnh không chứa URL hay câu lệnh, và công thức lấy từ chính máy đó.
- [Ước tính VRAM sai] → chạy thử thật trước khi báo sẵn sàng; tràn thì `out_of_memory` kèm số đo.
- [Trả từng phần qua NATS chậm] → phép thử ở task 1.1, so với gọi thẳng `llama-server`.
- [Tải hàng chục GB làm nghẽn mạng nhà] → mỗi máy tải một model một lúc.
- [Hugging Face giới hạn số lần gọi] → nhớ kết quả đọc 5 phút, báo `hf_rate_limited` rõ ràng.
- [Thư mục model dựng tay đang có] → nhận lại nếu file khớp mã băm, không tải lại.

## Migration Plan

| | Worker cũ | Worker mới |
|---|---|---|
| **Router cũ** | như hiện nay | model của `--adapters` chạy như hiện nay; model cài qua hub không gọi được |
| **Router mới** | model của nó chạy như hiện nay; máy không được chọn để cài | đầy đủ |

Nâng máy chủ trước, các máy khác sau, thứ tự nào cũng được.

Model nhạc đang dựng tay **không** tự chuyển. Trang mục Model có nút "Quản lý bằng hub" cho model có công thức cùng tên: router ghi `want` với `machines` là đúng các máy đang giữ nó, worker nhận lại file khớp (chuyển vào thư mục mới, không chép) và chỉ dựng phần thiếu. Chỉ bấm được khi **mọi** máy đang giữ model đó đã chạy bản mới (`old_worker` nêu tên máy chưa cập nhật) và hàng đợi cũ của nó đã trống (`jobs_waiting`). Trong lúc kiểm và ghi lệnh, router tạm giữ các yêu cầu tạo việc cho tên đó. Kho lưu `machines` dạng danh sách vì hub đang chạy đã có model nằm trên hai máy; trang chỉ cho cài mới lên một máy.

Xoá adapter cũ sau khi đối chiếu kết quả trên cùng một bài nhạc. Quay lại: gỡ quản lý, chạy worker với tên adapter cũ của bản phát hành trước.

## Open Questions

Không có câu hỏi nào làm đổi thứ sẽ được xây. Các mặc định người dùng có thể đổi nằm ở mục 5 của `KE-HOACH.md`.
