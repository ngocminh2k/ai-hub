# Kế hoạch: tải về, mở lên, dùng được

Viết ngày 2026-12-26. Trạng thái: **chờ duyệt, chưa viết dòng code nào.**

**Mục tiêu.** Người lạ tải ứng dụng AI Hub cho Windows hoặc Mac, mở lên, dán một link Hugging Face, và dùng được model đó từ mọi phần mềm trong mạng LAN.

**Đo bằng bài thử này** (gọi là *bài thử người lạ*), trên một máy sạch có GPU:

1. Tải file cài (`.exe` hoặc `.dmg`), mở lên, chọn "Máy chủ".
2. Giao diện hiện trong cửa sổ, biểu tượng hiện ở khay hệ thống. Dán link một model GGUF, bấm "Cài".
3. Hub tự chọn máy đủ điều kiện, máy đó tự tải, tự chạy thử, và model bị khoá vào máy đó.
4. Chat được với model ở mục "Dùng thử" và qua `POST /v1/chat/completions`.

Không gõ lệnh nào, không tự cài Python, NATS, Git hay Docker. Chưa qua bài thử này thì chưa gọi là xong.

---

## 1. Vì sao bản hiện tại chỉ là cái xác

Repo hôm nay có bộ định tuyến, hàng đợi, ghép máy, trang quản lý và tài liệu API. Nó thiếu mọi thứ để tự sống:

| Người tải repo cần | Hiện tại | Bằng chứng |
|---|---|---|
| Một ứng dụng để mở | Không có. Chỉ có script | |
| Khởi động được hub | Không. Phải tự cài NATS, tự viết `nats.conf`, tự tạo token, key, tác vụ tự chạy | `host_setup` dừng với "no NATS config at ..." khi chưa có file đó (`hub/pairing.py`) |
| Mời máy khác khi tải bằng ZIP | Không. Lệnh mời cần Git và thư mục Git | `bundle()` gọi `git ls-files` |
| Có một model để chạy | Không. Năm adapter nhạc trỏ vào `models/`, mà `serve.py`, danh sách thư viện và cách tải trọng số đều nằm ngoài repo | `.gitignore` có `models/` |
| Máy chưa có model vẫn chờ việc được | Không. Worker tự thoát | `hub/worker.py`: "no model installed on this machine: nothing to run" |
| Dán link Hugging Face | Chưa có | |
| Hub chọn máy, ra lệnh tải, khoá model vào máy | Chưa có. Mỗi máy tự khai model đã cài tay | |
| Dùng trên Mac | Chưa. Chưa đo được bộ nhớ GPU, đường dẫn viết theo Windows | `hub/vram.py`, `adapters/*.py` |
| Flow, Muse, 9router | Phải tự cài từng phần mềm | `README.md`, mục "Repo này không có sẵn" |

## 2. Trả lời ba câu hỏi

### Rust hay Python?

**Vỏ bằng Rust, lõi bằng Python.**

- **Rust (Tauri)** làm ứng dụng: file cài, khay hệ thống, cửa sổ, giữ cho hub luôn chạy. Đây là việc Rust làm tốt, và một bộ code ra cả `.exe` lẫn `.dmg`.
- **Python** giữ phần điều phối, ghép máy và API. Khoảng 2.100 dòng này đang chạy và có hơn 700 bài test. Model nhạc vẫn cần Python dù hub viết bằng gì.

Rust tính nhanh hơn Python, nhưng phần tính của hub quá nhỏ để thấy khác. Số đo ngày 2026-12-26 trên hub đang chạy, riêng dòng chọn máy là bản thử theo luật trong kế hoạch này:

| Việc | Thời gian | Do đâu |
|---|---|---|
| Hub thêm vào mỗi yêu cầu nhỏ | 2–4 ms | Một ảnh Flow mất khoảng 43 giây |
| Chọn máy trong 100 máy, mỗi máy 20 model | 0,02 ms | Tính toán |
| Hàng đợi | | NATS giữ, viết bằng Go |
| **Danh sách model** | **943 ms** | Mỗi lần gọi đều hỏi lại mọi dịch vụ |
| **Kết quả job, 10 yêu cầu cùng lúc** | **61 ms** | Mỗi lần gọi mở một kết nối NATS mới |
| **Nhận việc khi model đã nạp** | **tới 1 giây** | Worker nhìn hàng đợi mỗi giây một lần |
| **Nạp model** | **chờ thêm 1–4 giây** | Cố ý nhường máy rảnh hơn, kể cả khi không có máy nào khác |

Bốn dòng in đậm là chỗ chậm thật, do cách viết. Viết lại bằng Rust mà giữ cách đó thì vẫn chậm. Đợt 2 sửa cả bốn, với mức phải đạt ghi trong spec `hub-speed`. **Sửa xong mà không đạt vì Python thì chuyển đúng phần đó sang Rust.**

### Vì sao phải tự cài muse-flow2api?

Không nên phải thế; đó là chỗ còn thiếu. Hai repo vẫn tách nhau, vì `muse-flow2api` là bản fork phải theo repo gốc. Nhưng **ứng dụng sẽ tự tải và tự chạy nó**: người dùng chỉ bật một công tắc.

Đã thử ngày 2026-12-26: `muse-flow2api` ở commit `c1be0bb` chạy thẳng trên Windows bằng Python do `uv` tạo, **không cần Docker**. Trang quản trị mở được, danh sách model có `flow-image` và `flow-video`. Bản chạy đó chưa có worker Rust của Muse, và chưa tạo ảnh nào.

Hai việc không máy nào làm thay được: đăng nhập Google Flow, và đăng nhập nhà cung cấp trong 9router. Trang sẽ dẫn từng bước.

### Sao không lấy phần mềm có sẵn?

Đã xem hai phần mềm gần nhất (tài liệu ngày 2026-12-26):

| | Hợp ở đâu | Vì sao không dùng làm nền |
|---|---|---|
| **LocalAI 5.3** | Có chế độ nhiều máy, cũng dùng NATS, chọn máy theo nhãn | Trên Windows chỉ chạy được model GGUF, nên các model nhạc không chạy được; chế độ nhiều máy bắt buộc có PostgreSQL |
| **GPUStack 2.3** | Đúng kiểu dán link rồi chia máy | Máy chạy model chỉ hỗ trợ Linux |

Vậy ta giữ hub của mình và mượn đúng phần khó: `llama-server` của llama.cpp để chạy GGUF, `huggingface_hub` để tải, `uv` để dựng môi trường.

## 3. Sản phẩm sau khi xong

```text
                          Phần mềm trong LAN
                                 │  http://ai-hub.local:8131/v1  + một key
                                 ▼
 ┌───────────── MÁY CHỦ: ứng dụng AI Hub (Windows hoặc Mac) ─────────────┐
 │  [Rust] khay hệ thống · cửa sổ · giữ mọi thứ bên dưới luôn chạy       │
 │  ───────────────────────────────────────────────────────────────────  │
 │  Router + giao diện ── NATS ── Registry ── kho "model nào ở máy nào"  │
 │  Dịch vụ bật/tắt: [Google Flow] [9router]                             │
 │  Worker (máy chủ cũng chạy model được)                                │
 └───────────────┬───────────────────────────────────────┬───────────────┘
                 ▼                                       ▼
   MÁY A: cùng ứng dụng, Windows           MÁY B: cùng ứng dụng, Mac
   moss-music (khoá ở A, card NVIDIA)      qwen3-8b (khoá ở B, chip Apple)
```

**Một file cài cho mọi máy.** Lần đầu mở, ứng dụng hỏi: máy này là máy chủ, hay tham gia hub có sẵn. Tham gia thì gõ mã 8 số hiện ở máy chủ. Windows và Mac ghép lẫn với nhau được.

**Khay hệ thống**

| Biểu tượng | Thực đơn |
|---|---|
| Ba dạng: chạy tốt, cần chú ý, đã dừng | Trạng thái · Mở AI Hub · Mời máy · Khởi động lại · Chạy cùng máy tính · Mở thư mục nhật ký · Thoát |

Đóng cửa sổ thì hub vẫn chạy ở khay. "Thoát" mới dừng hub.

**Giao diện:** cửa sổ của ứng dụng và trình duyệt trên máy khác dùng chung một trang.

| Mục | Để làm gì |
|---|---|
| Tổng quan | Việc cần chú ý, các máy, VRAM đang dùng, mời máy |
| Model | Dán link, chọn máy, tiến độ tải, chuyển máy, gỡ |
| Dịch vụ | Bật Google Flow và 9router, các bước đăng nhập |
| Dùng thử | Chat, ảnh, video, nhạc |
| Cài đặt | Key, thư mục model, chạy cùng máy tính |

Mẫu giao diện được vẽ và duyệt trước khi viết code (task 1.3 của đợt 1).

**Mac làm được gì**

| | Windows + NVIDIA | Mac chip Apple |
|---|---|---|
| Máy chủ, ghép máy, khay, giao diện | Có | Có |
| Model GGUF bằng GPU | Có | Có, `llama-server` có bản cho Mac |
| `moss-music`, `muq-eval` | Có | Không, code hiện viết riêng cho CUDA |
| Ba model nhạc còn lại | Có | Chỉ bật sau khi chạy thử thật |
| Google Flow | Có | Chưa rõ, phải thử (ego lite có bản Mac) |

Mac chip Intel không hỗ trợ.

**Dán link thì chuyện gì xảy ra**

1. Hub đọc thông tin model từ Hugging Face: loại, dung lượng, giấy phép, có cần xin quyền không. Chưa tải gì.
2. Hub cho biết model **chạy được bằng cách nào**:
   - **File GGUF**: chạy bằng `llama-server`. Chat, đọc ảnh, embedding.
   - **Có công thức trong repo** (`recipes/`): năm model nhạc đang có, sau này thêm nữa.
   - **LLM ở định dạng gốc**: hub tìm và gợi ý bản GGUF tương ứng.
   - **Còn lại**: hub nói thẳng "chưa hỗ trợ" kèm lý do. Không tải về rồi mới báo hỏng.
3. Hub lập bảng từng máy: đủ hay thiếu VRAM, thiếu bao nhiêu ổ đĩa. Mặc định hub tự chọn; người dùng đổi được.
4. Hub ghi lệnh "model này thuộc máy này". Máy đó tải (có tiến độ, mất mạng thì tải tiếp), chạy thử một yêu cầu, đo VRAM thật rồi mới báo sẵn sàng.
5. Model bị **khoá vào máy đó**. Máy tắt thì model báo offline; hub không tự chuyển đi. Muốn đổi thì bấm "Chuyển máy".

**Nói thẳng giới hạn:** không ai làm được "dán bất kỳ link nào cũng chạy". Nhiều repo trên Hugging Face chỉ có trọng số, cần code riêng của tác giả. Tự chạy code lạ đó trên các máy trong nhà là mở cửa cho mã độc. Vì vậy code riêng chỉ chạy khi đã nằm trong `recipes/`, tức là đã có người đọc và ghim phiên bản.

## 4. Các đợt làm

Mỗi đợt có spec riêng trong `openspec/changes/`, viết trước code. Trong spec có tiêu chí đo được và danh sách task.

| Đợt | Spec | Xong thì có gì |
|---|---|---|
| **1. Ứng dụng** | [`add-desktop-app`](openspec/changes/add-desktop-app/) | File `.exe` và `.dmg`, khay hệ thống, cửa sổ, tham gia bằng mã. Mở lên là có hub |
| **2. Dán link là chạy** | [`add-model-install`](openspec/changes/add-model-install/) | Dán link, tự chọn máy, tự tải, khoá máy. Chat với model trong LAN. Năm model nhạc cài được bằng một nút. Bốn chỗ chậm được sửa |
| **Phát hành 1** | | Qua *bài thử người lạ*. Từ đây repo không còn là cái xác |
| **3. Dịch vụ kèm theo** | [`add-managed-services`](openspec/changes/add-managed-services/) | Bật Google Flow và 9router ngay trong ứng dụng, không cần Docker |
| **4. Thêm loại model** | viết spec khi tới đợt | Chép lời (Whisper), embedding không phải GGUF, tạo ảnh bằng diffusers. Mỗi loại là một công thức chung nhận tên repo, dùng lại toàn bộ đợt 2 |

- Đợt 1 và 2 làm **song song được**: đợt 1 làm ứng dụng và phần ghép máy, đợt 2 làm worker, router và phần cài model. Chỗ chung là `hub/tools.py`, nên làm nó trước tiên (task 1.1 của đợt 1).
- Đợt 3 cần đợt 1 xong. Đợt 4 cần đợt 2 xong.
- Mỗi đợt mở đầu bằng phép thử. Hỏng thì sửa thiết kế trước khi viết tiếp.
- **Windows và Mac dùng chung code từ đầu**, và mỗi thay đổi được kiểm trên cả hai bằng GitHub Actions. Bản Mac chỉ gọi là chính thức sau khi thử trên một Mac thật; bản Windows không phải chờ.

## 5. Quyết định cần bạn chốt

Không trả lời thì làm theo cột "Mặc định".

| # | Câu hỏi | Mặc định | Vì sao |
|---|---|---|---|
| 1 | Cài và xoá model có cần key riêng không? | Có, `admin-key.txt` | Key hiện tại nằm trong mọi phần mềm. Dùng chung thì phần mềm nào cũng ra lệnh được cho máy tải 50 GB hoặc xoá model |
| 2 | Máy giữ model bị tắt thì có tự chuyển model sang máy khác không? | Không | Đúng nghĩa "khoá". Tự chuyển là tải lại hàng chục GB mà không hỏi |
| 3 | Máy vừa ghép có nhận lệnh cài model ngay không? | Có, tắt được trên từng máy | Để người mới không phải cấu hình gì thêm |
| 4 | Có mua chứng chỉ ký ứng dụng không? | Chưa | Không có thì lần đầu mở, Windows hiện SmartScreen và Mac bắt bấm "Open Anyway"; trang tải sẽ hướng dẫn. Tài khoản Apple Developer giá 99 USD mỗi năm; Windows cần chứng chỉ riêng |
| 5 | Có máy Mac chip Apple nào để thử không? | Coi như chưa có | GitHub Actions kiểm được cài, ghép và API, không kiểm được khay, quyền mạng và GPU thật |
| 6 | Đợt 3 chạy Flow không Docker? | Có | Đã thử chạy được. Máy đang dùng Docker thì hub nhận bản đang chạy, không cài đè |
| 7 | Model D3 | Không đưa vào repo | Là model riêng. Người khác không thấy mục này trên trang |

## 6. Cách làm và luật của repo

- **Spec trước, test trước, code sau.** Đổi hành vi thì sửa spec trước, kể cả sửa nhỏ. Không đạt tiêu chí thì đưa số ra hỏi, không tự nới spec.
- **Không sửa code trên bản đang chạy.** Test không chạm hub thật, `~/.nats-lan` thật, tác vụ tự chạy thật hay mạng LAN thật.
- **Máy sạch để thử:** GitHub Actions `windows-latest` và `macos-latest` cho phần cài đặt và một model GGUF nhỏ. Phần GPU thử trên máy thật.
- **Repo này công khai.** Không đưa vào: token, key, tên máy thật, địa chỉ email, tài liệu nội bộ.
- **Phần mềm tải từ ngoài** đều ghim phiên bản và kiểm SHA-256.
- Giữ nguyên API đang có. Phần mềm đang gọi hub không phải sửa gì.

## 7. Bắt đầu ở phiên làm việc mới

Mở phiên trong thư mục repo này, rồi nói: **"đọc KE-HOACH.md, làm đợt 1 và đợt 2"**.

Thứ tự đọc: file này, rồi `proposal.md`, `design.md`, `specs/`, `tasks.md` của đợt đang làm.

```powershell
openspec list                                # các đợt và tiến độ
openspec validate --all --strict             # spec hợp lệ
.\.venv\Scripts\python -m pytest -q tests    # toàn bộ test, cần nats-server trong PATH
```

Code nên đọc trước: `hub/worker.py` (nhận việc, VRAM), `hub/registry.py` (nhịp báo), `hub/pairing.py` (`host_setup`, `bundle`), `gateway/router.py` (`ROUTES`, `catalog`, `_route`), `adapters/muq_eval.py` (mẫu một model chạy trong tiến trình con). Mẫu ứng dụng Tauri có khay hệ thống: `desktop/src-tauri/src/lib.rs` trong repo `muse-flow2api`.
