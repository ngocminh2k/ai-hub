# Kế hoạch: một repo, tải về là dùng được

Viết ngày 2026-12-26. Trạng thái: **chờ duyệt, chưa viết dòng code nào.**

**Mục tiêu.** Người lạ tải đúng repo này, chạy một file cài, dán một link Hugging Face, và dùng được model đó từ mọi phần mềm trong mạng LAN.

**Đo bằng bài thử này** (gọi là *bài thử người lạ*), trên một máy Windows sạch có card NVIDIA:

1. Tải ZIP của repo, giải nén, chạy `setup.bat`.
2. Trang quản lý tự mở. Dán link một model GGUF, bấm "Cài".
3. Hub tự chọn máy đủ điều kiện, máy đó tự tải, tự chạy thử, và model bị khoá vào máy đó.
4. Chat được với model ở tab "Dùng thử" và qua `POST /v1/chat/completions`.

Không gõ lệnh nào, không tự cài Python, NATS, Git hay Docker. Chưa qua bài thử này thì chưa gọi là xong.

---

## 1. Vì sao bản hiện tại chỉ là cái xác

Repo hôm nay có bộ định tuyến, hàng đợi, ghép máy, trang quản lý và tài liệu API. Nó thiếu mọi thứ để tự sống:

| Người tải repo cần | Hiện tại | Bằng chứng |
|---|---|---|
| Khởi động được hub | Không. Phải tự cài NATS, tự viết `nats.conf`, tự tạo token, key, tác vụ tự chạy | `host_setup` dừng với "no NATS config at ..." khi chưa có file đó (`hub/pairing.py`) |
| Mời máy khác khi tải bằng ZIP | Không. Lệnh mời cần Git và thư mục Git | `bundle()` gọi `git ls-files` |
| Có một model để chạy | Không. Năm adapter nhạc trỏ vào `models/`, mà `serve.py`, danh sách thư viện và cách tải trọng số đều nằm ngoài repo | `.gitignore` có `models/` |
| Máy chưa có model vẫn chờ việc được | Không. Worker tự thoát | `hub/worker.py`: "no model installed on this machine: nothing to run" |
| Dán link Hugging Face | Chưa có | |
| Hub chọn máy, ra lệnh tải, khoá model vào máy | Chưa có. Mỗi máy tự khai model đã cài tay | |
| Flow, Muse, 9router | Phải tự cài từng phần mềm | `README.md`, mục "Repo này không có sẵn" |

## 2. Trả lời ba câu hỏi

### Vì sao không viết bằng Rust?

Vì Rust không chữa được bệnh nào trong bảng trên. Repo rỗng do thiếu phần cài đặt và thiếu phần quản lý model, không phải do ngôn ngữ.

- Hub chỉ chuyển yêu cầu và chờ. Phần nặng nằm trong model, vốn đã chạy bằng C++ và CUDA. Tạo một ảnh Flow mất khoảng 43 giây; viết lại hub bằng Rust không làm nó nhanh lên.
- Phần lớn model ngoài nhóm GGUF cần Python (PyTorch). Hub viết bằng Rust thì vẫn phải kèm Python.
- Hub hiện có khoảng 2.100 dòng Python và hơn 700 bài test đang xanh. Viết lại là làm lại từ đầu để được đúng thứ đang có.

Cái hay thật sự của Rust là **một file .exe, không cần cài Python**. Ta có được điều đó bằng cách khác: `setup.bat` tải `uv` (một file, viết bằng Rust), và `uv` tự tải Python riêng cho hub. Phần nào cần tốc độ thì đã dùng đồ viết sẵn: `nats-server` (Go), `llama-server` (C++), worker Rust của Muse.

**Khi nào xét lại:** khi đo được chính hub là chỗ nghẽn, hoặc khi muốn một ứng dụng có biểu tượng khay hệ thống. Lúc đó chỉ viết phần vỏ bằng Rust.

### Vì sao phải tự cài muse-flow2api?

Không nên phải thế; đó là chỗ còn thiếu. Hai repo vẫn tách nhau, vì `muse-flow2api` là bản fork phải theo repo gốc. Nhưng **hub sẽ tự tải và tự chạy nó**: người dùng chỉ bật một công tắc trên trang.

Đã thử ngày 2026-12-26: `muse-flow2api` ở commit `c1be0bb` chạy thẳng trên Windows bằng Python do `uv` tạo, **không cần Docker**. Trang quản trị mở được, danh sách model có `flow-image` và `flow-video`. Bản chạy đó chưa có worker Rust của Muse, và chưa tạo ảnh nào.

Hai việc không máy nào làm thay được: đăng nhập Google Flow, và đăng nhập nhà cung cấp trong 9router. Trang sẽ dẫn từng bước.

### Sao không lấy phần mềm có sẵn?

Đã xem hai phần mềm gần nhất (tài liệu ngày 2026-12-26):

| | Hợp ở đâu | Vì sao không dùng làm nền |
|---|---|---|
| **LocalAI 5.3** | Có chế độ nhiều máy, cũng dùng NATS, chọn máy theo nhãn | Trên Windows chỉ chạy được model GGUF; chế độ nhiều máy bắt buộc có PostgreSQL. Các model nhạc không chạy được |
| **GPUStack 2.3** | Đúng kiểu dán link rồi chia máy | Máy chạy model chỉ hỗ trợ Linux |

Vậy ta giữ hub của mình và mượn đúng phần khó: `llama-server` của llama.cpp để chạy GGUF, `huggingface_hub` để tải, `uv` để dựng môi trường.

## 3. Sản phẩm sau khi xong

```text
                         Phần mềm trong LAN
                                │  http://ai-hub.local:8131/v1  + một key
                                ▼
 ┌──────────────────────── MÁY CHỦ (setup.bat) ────────────────────────┐
 │  Router + trang quản lý ── NATS ── Registry ── kho "ai cài gì ở đâu"│
 │  Dịch vụ bật/tắt: [Google Flow + Muse] [9router]                    │
 │  Worker (máy chủ cũng chạy model được)                              │
 └──────────────┬──────────────────────────────────────┬───────────────┘
                ▼                                      ▼
        MÁY A: worker                          MÁY B: worker
        qwen3-8b  (khoá ở A)                   moss-music (khoá ở B)
```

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
| **1. Cài một lần** | [`add-one-command-host`](openspec/changes/add-one-command-host/) | ZIP + `setup.bat` là có hub, trang quản lý và worker chạy. Mời máy khác không cần Git |
| **2. Dán link là chạy** | [`add-model-install`](openspec/changes/add-model-install/) | Dán link, tự chọn máy, tự tải, khoá máy. Chat với model trong LAN. Năm model nhạc cài được bằng một nút |
| **Phát hành 1** | | Qua *bài thử người lạ*. Từ đây repo không còn là cái xác |
| **3. Dịch vụ kèm theo** | [`add-managed-services`](openspec/changes/add-managed-services/) | Bật Google Flow và 9router ngay trên trang, không cần Docker |
| **4. Thêm loại model** | viết spec khi tới đợt | Chép lời (Whisper), embedding, tạo ảnh bằng diffusers. Mỗi loại là một công thức chung nhận tên repo, dùng lại toàn bộ đợt 2 |

- Đợt 1 và 2 làm **song song được**: đợt 1 sửa phần cài và ghép máy, đợt 2 sửa worker, router và trang. Chỗ chung là `hub/tools.py`, nên làm nó trước tiên (task 1.1 của đợt 1).
- Đợt 3 cần đợt 1 xong. Đợt 4 cần đợt 2 xong.
- Đợt 2 mở đầu bằng hai phép thử (task 1.1 và 1.2). Hỏng thì sửa thiết kế trước khi viết tiếp.

## 5. Quyết định cần bạn chốt

Không trả lời thì làm theo cột "Mặc định".

| # | Câu hỏi | Mặc định | Vì sao |
|---|---|---|---|
| 1 | Cài và xoá model có cần key riêng không? | Có, `admin-key.txt` | Key hiện tại nằm trong mọi phần mềm. Dùng chung thì phần mềm nào cũng ra lệnh được cho máy tải 50 GB hoặc xoá model |
| 2 | Máy giữ model bị tắt thì có tự chuyển model sang máy khác không? | Không | Đúng nghĩa "khoá". Tự chuyển là tải lại hàng chục GB mà không hỏi |
| 3 | Máy vừa ghép có nhận lệnh cài model ngay không? | Có, tắt được trên từng máy | Để người mới không phải cấu hình gì thêm |
| 4 | Đợt 3 chạy Flow không Docker? | Có | Đã thử chạy được. Máy đang dùng Docker thì hub nhận bản đang chạy, không cài đè |
| 5 | Model D3 | Không đưa vào repo | Là model riêng. Người khác không thấy mục này trên trang |

## 6. Cách làm và luật của repo

- **Spec trước, test trước, code sau.** Đổi hành vi thì sửa spec trước, kể cả sửa nhỏ. Không đạt tiêu chí thì đưa số ra hỏi, không tự nới spec.
- **Không sửa code trên bản đang chạy.** Test không chạm hub thật, `~/.nats-lan` thật, tác vụ tự chạy thật hay mạng LAN thật.
- **Máy sạch để thử:** GitHub Actions `windows-latest` cho phần cài đặt và một model GGUF nhỏ chạy bằng CPU. Phần GPU thử trên máy thật.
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

Code nên đọc trước: `hub/worker.py` (nhận việc, VRAM), `hub/registry.py` (nhịp báo), `hub/pairing.py` (`host_setup`, `bundle`), `gateway/router.py` (`ROUTES`, `catalog`, `_route`), `adapters/muq_eval.py` (mẫu một model chạy trong tiến trình con).
