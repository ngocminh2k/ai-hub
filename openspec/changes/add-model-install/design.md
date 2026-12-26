# Thiết kế

## Context

Hôm nay một model là một file trong `adapters/` cộng một thư mục `models/<tên>/` dựng tay. Năm adapter nhạc gần như giống nhau: mở tiến trình con, gửi một dòng JSON, đọc một dòng JSON, tắt khi rảnh. Worker đã có sẵn phần khó: hàng đợi theo tên model, chờ đủ VRAM, nhả model rảnh lâu nhất, ưu tiên máy đã nạp sẵn. NATS chia việc theo tên model, nên **model chỉ có trên máy A thì chỉ máy A nhận việc**: phần "khoá máy" đã có nền sẵn.

## Goals / Non-Goals

**Goals:** một cơ chế chung cho mọi loại model; trạng thái sống qua việc khởi động lại; không chạy code chưa ai đọc.

**Non-Goals:** xem `proposal.md`.

## Decisions

### 1. Hai kho: "muốn gì" và "đang có gì"
Kho bền `AIMODELS` trong NATS, không hết hạn:

| Khoá | Ai ghi | Nội dung |
|---|---|---|
| `want.<tên>` | chỉ router | repo, commit, cách chạy, danh sách file kèm kích thước và mã băm, tham số, `machines`, VRAM ước tính |
| `have.<máy>.<tên>` | chỉ worker của máy đó | trạng thái, phần trăm, lỗi, VRAM đo được, phiên bản đang có |

Mỗi khoá có đúng một người ghi, nên không có tranh chấp. Worker theo dõi `want.*`: có tên mình mà chưa đủ thì cài, hết tên mình thì gỡ. Máy tắt lúc ra lệnh thì khi bật lên tự làm. Đây là vòng đối chiếu, không phải chuỗi lệnh, nên không cần xử lý riêng cho từng kiểu mất kết nối.
Đã cân nhắc: gửi lệnh "cài đi" qua NATS. Bỏ, vì máy đang tắt sẽ lỡ lệnh.

### 2. Thông tin máy là một nhịp báo riêng
`ai.registry.machine`, mỗi 10 giây: tên máy, hệ điều hành, phiên bản worker, tên GPU và loại (`cuda`, `metal`, `cpu`), VRAM tổng và trống, RAM, ổ đĩa trống ở thư mục model, các cách chạy hỗ trợ, có nhận lệnh cài không. Registry cũ bỏ qua subject này.

### 3. Ba cách chạy, một giao diện
Một lớp `Served` thay cho năm adapter nhạc: quản lý tiến trình con, hạn giờ, tắt khi rảnh. Có hai kiểu con:
- **`llama`**: `llama-server` nghe `127.0.0.1` ở cổng ngẫu nhiên với key ngẫu nhiên.
- **`recipe`**: `recipes/<tên>/` gồm `recipe.json`, `serve.py`, `requirements.lock`. Giao thức JSON từng dòng như hiện nay, nay bắt buộc có dòng `{"ready": true, "device": ...}`.

`recipe.json`: repo và commit trên Hugging Face, file cần tải, repo code (địa chỉ và commit), loại GPU chạy được, VRAM đã đo, hành động, ví dụ để chạy thử, giấy phép, có được dùng thương mại không.
`moss-music` và `muq-eval` hiện viết riêng cho CUDA nên chỉ chọn được máy NVIDIA; ba model nhạc còn lại chỉ ghi thêm `metal` hoặc `cpu` sau khi đã chạy thật trên Mac.
Đợt 4 chỉ thêm công thức chung nhận tên repo làm tham số, không thêm cơ chế.

### 4. Chọn cách chạy theo thứ tự
1. Repo có trong một `recipe.json` → công thức.
2. Có file `.gguf` → `llama`. Nhiều bản nén thì hiện danh sách, chọn sẵn bản tốt nhất vừa máy.
3. Là model ngôn ngữ dạng gốc → tìm bản GGUF bằng bộ lọc `base_model:quantized:<repo>` của Hugging Face (đã thử: `Qwen/Qwen3-8B` ra đúng các bản GGUF), hiện để người dùng chọn.
4. Còn lại → chưa hỗ trợ, nêu loại model.

### 5. Ước tính trước, đo sau
Ước tính cho GGUF: dung lượng file chính và file đọc ảnh, cộng bộ nhớ ngữ cảnh theo thông số trong đầu file, cộng 500 MB. Công thức: số đã đo trong `recipe.json`. Sau lần chạy thử, worker ghi số đo thật và mọi quyết định sau dùng số đó.
Ngữ cảnh mặc định 8.192 token, đổi được khi cài.

### 6. Chọn máy
Loại các máy: offline, worker bản cũ, không nhận lệnh cài, không có GPU phù hợp, VRAM tổng < cần + 500 MB, ổ đĩa trống < phần phải tải × 1,1 + 10 GB. Trong các máy còn lại, chọn máy có tỉ lệ (tổng VRAM của các model đã khoá ÷ VRAM tổng) thấp nhất; bằng nhau thì máy còn nhiều ổ đĩa hơn; vẫn bằng thì theo tên. Hàm thuần, không gọi mạng, nên test hết được.
Dùng VRAM **tổng**, không phải VRAM trống: lúc bấm cài, máy có thể đang bận việc khác. Trên Mac, "VRAM tổng" là phần bộ nhớ chung mà hệ thống cho GPU dùng.

### 7. Yêu cầu trực tiếp phải theo luật VRAM
Chat không đi qua hàng đợi được. Subject mới `ai.<tên>.http`: router gửi yêu cầu, worker trả phần đầu, các đoạn dữ liệu, rồi phần cuối, tới một hộp thư riêng. Trước khi nạp model, đường này dùng chung khoá nạp và phép kiểm chỗ trống với hàng đợi (`load`, `_room`). Hiện nay lệnh gọi đồng bộ bỏ qua luật này; giữ như vậy thì chat sẽ làm tràn VRAM khi có việc nhạc.
Khách ngắt kết nối thì router gửi lệnh huỷ, worker đóng kết nối tới `llama-server`, và nó ngừng sinh chữ.

### 8. Tên model
Tên gọi trong API: chữ thường, số, gạch ngang, tối đa 48 ký tự (ví dụ `qwen3-8b-q4-k-m`), vì NATS không nhận dấu chấm và gạch chéo trong tên. Router tìm tên trong hub trước, rồi mới tới luật cũ (`muse-`, `flow-`, 9router). Không cho đặt tên bắt đầu bằng `muse-`, `flow-` hay trùng tên đang có trong `/v1/models`.

### 9. An toàn
- Không bao giờ bật `trust_remote_code` cho link người dùng dán. Code riêng chỉ chạy từ `recipes/`, ghim commit.
- Đường tự động chỉ tải `.gguf` và file mô tả. Không nạp file pickle ngoài công thức.
- Ghim commit lúc đọc link, và kiểm SHA-256 của từng file lớn theo số Hugging Face công bố.
- Chỉ gọi `huggingface.co`. Người dùng dán địa chỉ khác thì từ chối, nên hub không thành công cụ dò mạng nội bộ.
- Đường dẫn file trong repo được kiểm trước khi ghi, không cho thoát khỏi thư mục model.
- Model cần xin quyền: token Hugging Face nhập **trên chính máy đó** bằng `hub hf-login`, không đi qua trang web vì trang chạy HTTP.

### 10. Ổ đĩa
Thư mục model đổi được trên từng máy (`~\.nats-lan\worker.json`). Bộ nhớ đệm của `uv` đặt cùng ổ với model để các môi trường PyTorch dùng chung file thay vì chép mỗi nơi vài GB.

### 11. API quản trị

| Đường dẫn | Việc |
|---|---|
| `POST /v1/admin/models/inspect` | `{source}` → cách chạy, lựa chọn, giấy phép, bảng từng máy |
| `POST /v1/admin/models` | `{source, file?, name?, machine?, context?}` → 202 |
| `GET /v1/admin/models` | mọi model, máy, trạng thái, tiến độ |
| `PATCH /v1/admin/models/{tên}` | `{machine}` chuyển máy, `{retry: true}` thử lại |
| `DELETE /v1/admin/models/{tên}` | gỡ |

`machine` nhận tên máy, bỏ trống là tự chọn. Kho lưu danh sách `machines` vì hub đang chạy đã có model nằm trên hai máy; trang và API chỉ đặt một máy cho tới khi có người cần hơn.

### 12. Bỏ khoảng chờ của hub
- **Nhận việc:** router phát `ai.wake.<tên>` ngay sau khi đưa việc vào hàng đợi; worker đang chờ thì tỉnh dậy và chạy đúng đoạn kiểm hiện có. Mất tín hiệu thì nhịp 1 giây cũ vẫn nhận được việc. Không đổi luật chia việc.
- **Chờ nhường 1 tới 4 giây:** bỏ qua khi `want.<tên>` chỉ có một máy.
- **Kết nối NATS:** router giữ một kết nối trong một vòng lặp nền thay vì mở TLS cho mỗi yêu cầu.
- **Danh sách model:** nhớ phần của 9router và Muse 5 giây; phần của hub luôn đọc mới.
Đo lại bằng đúng phép đo đã ghi trong `hub-speed`. Không đạt mà nguyên nhân là Python thì đưa số ra để quyết định chuyển phần đó sang Rust.

## Risks / Trade-offs

- [Trả từng phần qua NATS chậm hoặc mất đoạn] → phép thử ở task 1.1, có số để so với gọi thẳng `llama-server`.
- [Ước tính VRAM sai] → chạy thử thật trên máy trước khi báo sẵn sàng; tràn thì báo hỏng kèm số đo, không báo sẵn sàng.
- [Trọng số có điều kiện sử dụng] → hiện giấy phép trước khi cài. Ví dụ bộ mã hoá của `muq-eval` cấm dùng thương mại.
- [Tải hàng chục GB làm nghẽn mạng nhà] → mỗi máy tải một model một lúc.
- [Thư mục model dựng tay đang có] → nhận lại nếu file khớp, không tải lại.

## Migration Plan

Hub cũ: `run-worker.ps1 -Adapters ...` vẫn chạy như trước. Lần đầu dùng bản mới, model nhạc có sẵn được nhận lại theo công thức cùng tên và khoá vào các máy đang giữ nó. Xoá năm adapter cũ sau khi đối chiếu kết quả trên cùng một bài nhạc. Quay lại: chạy worker với tên adapter cũ.

## Open Questions

Không có câu hỏi nào làm đổi thứ sẽ được xây. Các mặc định người dùng có thể đổi nằm ở mục 5 của `KE-HOACH.md`.
