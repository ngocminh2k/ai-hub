# Kế hoạch: tải về, mở lên, dùng được

Viết ngày 2026-12-26. Trạng thái: **đã duyệt ngày 2026-12-27, đang làm đợt 1 và 2.** Spec đã qua một vòng phản biện của hội đồng năm ghế cùng ngày; kết quả ở mục 8.

**Mục tiêu.** Người lạ tải ứng dụng AI Hub cho Windows hoặc Mac, mở lên, dán một link Hugging Face, và dùng được model đó từ mọi phần mềm trong mạng LAN hoặc qua Tailscale.

**Nguyên tắc (chủ sản phẩm chốt ngày 2026-12-26).** Hub chạy trong LAN hoặc Tailscale, không đưa ra Internet công khai. Ưu tiên dễ dùng, dễ điều khiển từ mọi máy hơn là khoá chặt. Đổi lại, **không được nhầm**: nhầm hub, nhầm máy, nhầm model, hay hai người sửa đè nhau. Khi phân vân: giữ thứ chống nhầm, bỏ thứ chỉ chống kẻ trộm mà làm khó người dùng.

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

### Flow và Muse nằm trong repo này
Quyết định 2026-12-27, thay cho cách cũ là tải `muse-flow2api` về. Hub phải đứng độc lập: repo bên đó đổi, bị xoá hoặc ngừng thì hub vẫn đủ tính năng. Phần code cần dùng (giấy phép MIT) được đưa vào repo này, đi kèm bộ cài. Người dùng không tải repo nào khác và không cần Docker.

Đã thử ngày 2026-12-26: `muse-flow2api` ở commit `c1be0bb` chạy thẳng trên Windows bằng Python do `uv` tạo, **không cần Docker**. Trang quản trị mở được, danh sách model có `flow-image` và `flow-video`. Bản chạy đó chưa có worker Rust của Muse, và chưa tạo ảnh nào.

Hai việc không máy nào làm thay được: đăng nhập Google Flow, và đăng nhập nhà cung cấp trong 9router. Trang sẽ dẫn từng bước.

### Sao không lấy phần mềm có sẵn?

Đã xem hai phần mềm gần nhất (tài liệu ngày 2026-12-26):

| | Hợp ở đâu | Vì sao không dùng làm nền |
|---|---|---|
| **LocalAI 5.3** | Có chế độ nhiều máy, cũng dùng NATS, chọn máy theo nhãn | Trên Windows chỉ chạy được model GGUF, nên các model nhạc không chạy được; chế độ nhiều máy bắt buộc có PostgreSQL |
| **GPUStack 2.3** | Đúng kiểu dán link rồi chia máy | Máy chạy model chỉ hỗ trợ Linux |

Vậy ta giữ hub của mình và mượn đúng phần khó: `llama-server` của llama.cpp để chạy GGUF, `uv` để dựng môi trường. Phần tải tự viết bằng thư viện chuẩn: `huggingface_hub` không tải tiếp được sau khi máy khởi động lại.

## 3. Sản phẩm sau khi xong

```text
                    Phần mềm trong LAN hoặc Tailscale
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

**Một file cài cho mọi máy.** Lần đầu mở, ứng dụng hỏi: máy này là máy chủ, hay tham gia hub có sẵn. Tham gia thì gõ mã 8 số lấy trên trang của hub. Windows và Mac ghép lẫn với nhau được, ở cùng mạng hay ở xa qua Tailscale. Laptop mang ra khỏi nhà tự chuyển sang Tailscale, không phải ghép lại.

**Khay hệ thống**

| Biểu tượng | Thực đơn |
|---|---|
| Ba dạng: chạy tốt, cần chú ý, đã dừng | Trạng thái · Mở AI Hub · Mời máy · Máy này · Khởi động lại · Chạy cùng máy tính · Mở thư mục nhật ký · Thoát |

Đóng cửa sổ thì hub vẫn chạy ở khay. "Thoát" mới dừng hub.

**Giao diện:** cửa sổ của ứng dụng và trình duyệt trên máy khác dùng chung một trang và **làm được như nhau**: cài, gỡ, chuyển model, mời máy, đổi tên máy. Mở link hoặc quét mã QR một lần là vào thẳng từ lần sau.

| Mục | Để làm gì |
|---|---|
| Tổng quan | Việc cần chú ý, các máy, VRAM đang dùng, mời máy, mở từ máy khác (link, QR), địa chỉ và key để dùng từ phần mềm khác |
| Model | Dán link, chọn máy, tiến độ tải, chuyển máy, gỡ |
| Dịch vụ (từ đợt 3) | Bật Google Flow và 9router, các bước đăng nhập |
| Dùng thử | Chat, ảnh, video, nhạc |

Tên máy, việc nhận lệnh cài và token Hugging Face (nhập một lần cho cả hub) đổi được trên trang. Thư mục model và tự chạy cùng máy tính thì đổi ngay trên máy đó, ở màn hình **"Máy này"** mở từ khay.

Mẫu giao diện được vẽ và duyệt trước khi viết code (task 1.4 của đợt 1).

**Mac làm được gì**

| | Windows + NVIDIA | Mac chip Apple |
|---|---|---|
| Máy chủ, ghép máy, khay, giao diện | Có | Có |
| Model GGUF bằng GPU | Có | Có, `llama-server` có bản cho Mac |
| `moss-music`, `muq-eval` | Có | Không, code hiện viết riêng cho CUDA |
| Ba model nhạc còn lại | Có | Chỉ bật sau khi chạy thử thật |
| Google Flow | Có | Chưa rõ, phải thử (ego lite có bản Mac) |

Mac chip Intel không hỗ trợ. Máy Windows không có card NVIDIA vẫn chạy được model GGUF bằng CPU, chậm hơn nhiều; hub chỉ tự chọn nó khi không máy GPU nào đủ.

**Dán link thì chuyện gì xảy ra**

1. Hub đọc thông tin model từ Hugging Face: loại, dung lượng, giấy phép, có cần xin quyền không. Chưa tải gì.
2. Hub cho biết model **chạy được bằng cách nào**:
   - **File GGUF**: chạy bằng `llama-server`. Chat, đọc ảnh, embedding.
   - **Có công thức trong repo** (`recipes/`): năm model nhạc đang có, sau này thêm nữa.
   - **LLM ở định dạng gốc**: hub tìm và gợi ý bản GGUF tương ứng.
   - **Còn lại**: hub nói thẳng "chưa hỗ trợ" kèm lý do. Không tải về rồi mới báo hỏng.
3. Hub lập bảng từng máy: đủ hay thiếu VRAM, thiếu bao nhiêu ổ đĩa. Mặc định hub tự chọn; người dùng đổi được.
4. Hub ghi lệnh "model này thuộc máy này", kèm mã hub, mã máy và mã lần cài, để không máy nào làm nhầm phần của máy khác. Máy đó tải (có tiến độ, mất mạng thì tải tiếp), chạy thử một yêu cầu, đo VRAM thật rồi mới báo sẵn sàng.
5. Model bị **khoá vào máy đó**. Máy tắt thì model báo offline; hub không tự chuyển đi. Muốn đổi thì bấm "Chuyển máy".

**Nói thẳng giới hạn:** không ai làm được "dán bất kỳ link nào cũng chạy". Nhiều repo trên Hugging Face chỉ có trọng số, cần code riêng của tác giả. Tự chạy code lạ đó trên các máy trong nhà là mở cửa cho mã độc. Vì vậy code riêng chỉ chạy khi đã nằm trong `recipes/`, tức là đã có người đọc và ghim phiên bản.

## 4. Các đợt làm

Mỗi đợt có spec riêng trong `openspec/changes/`, viết trước code. Trong spec có tiêu chí đo được và danh sách task.

| Đợt | Spec | Xong thì có gì |
|---|---|---|
| **1. Ứng dụng** | [`add-desktop-app`](openspec/changes/add-desktop-app/) | File `.exe` và `.dmg`, khay hệ thống, cửa sổ, tham gia bằng mã. Mở lên là có hub |
| **2. Dán link là chạy** | [`add-model-install`](openspec/changes/add-model-install/) | Dán link, tự chọn máy, tự tải, khoá máy. Chat với model trong LAN. Nhiều chương trình dùng chung model thì chia lượt, thấy còn chờ bao lâu, huỷ được. Bốn chỗ chậm được sửa. Năm model nhạc cài bằng một nút ra ngay sau phát hành 1 |
| **Phát hành 1** | | Qua *bài thử người lạ*. Từ đây repo không còn là cái xác |
| **3. Dịch vụ kèm theo** | [`add-managed-services`](openspec/changes/add-managed-services/) | Bật Google Flow và 9router ngay trong ứng dụng, không cần Docker |
| **4. Thêm loại model** | viết spec khi tới đợt | Chép lời (Whisper), embedding không phải GGUF, tạo ảnh bằng diffusers. Mỗi loại là một công thức chung nhận tên repo, dùng lại toàn bộ đợt 2 |

- Đợt 1 và 2 **chỉ song song được một phần**: cả hai cùng sửa `hub/worker.py`, `hub/registry.py`, `gateway/router.py` và `gateway/ui/`. Thứ tự làm:

| Chặng | Việc | Chạy song song |
|---|---|---|
| 1. Phép thử và nền | Đ1: 1.1–1.4 · Đ2: 1.1, 1.2 | Được, mỗi task một người |
| 2. Nền của router và worker | Đ1: 2.2, rồi 2.3 | Một người |
| 3. Ba nhánh rời nhau | **A** ứng dụng: Đ1 3.1–3.4, 3.7, 3.8 · **B** phần mới của đợt 2: 2.1–2.3, 3.1 · **C** ghép máy: Đ1 2.1, 2.4, 2.5, 2.8, rồi 2.9, 2.10 | Ba người |
| 4. Nối vào worker và router | Đ1: 2.6, 2.7 · Đ2: 3.2, 4.1, 4.6, 4.7, rồi 3.3–3.6, 4.2–4.4 | Một người giữ hai file đó, làm lần lượt |
| 5. Giao diện | Đ1: 4.1 · Đ2: 5.1, 5.2 | Một người |
| 6. Kiểm | Đ1: 3.5, 3.6, 3.9, 4.2, 4.3, 5.x · Đ2: 4.5, 6.x | Được |
| Sau phát hành 1 | Đ2: 7.1, 7.2 (năm model nhạc) | Song song với đợt 3 |

- Đợt 3 cần đợt 1 xong. Đợt 4 cần đợt 2 xong.
- Mỗi đợt mở đầu bằng phép thử. Hỏng thì sửa thiết kế trước khi viết tiếp.
- **Windows và Mac dùng chung code từ đầu**, và mỗi thay đổi được kiểm trên cả hai bằng GitHub Actions. Bản Mac chỉ gọi là chính thức sau khi thử trên một Mac thật; bản Windows không phải chờ.

## 5. Quyết định

Chủ sản phẩm giao toàn quyền đề xuất ngày 2026-12-26. Cột "Chốt" là cách sẽ làm; muốn đổi dòng nào thì nói dòng đó.

| # | Câu hỏi | Chốt | Vì sao |
|---|---|---|---|
| 1 | Cài và xoá model có cần key riêng không? | Không, một key cho mọi việc | Dễ dùng hơn. Lệnh thay đổi model phải nêu đúng phiên bản đang thấy, nên không gọi trúng do vô tình |
| 2 | Máy giữ model bị tắt thì có tự chuyển model sang máy khác không? | Không | Đúng nghĩa "khoá". Tự chuyển là tải lại hàng chục GB mà không hỏi |
| 3 | Máy vừa ghép có nhận lệnh cài model ngay không? | Có, tắt được cho từng máy, từ trang | Để người mới không phải cấu hình gì thêm |
| 4 | Có mua chứng chỉ ký ứng dụng không? | Chưa | Không có thì lần đầu mở, Windows hiện SmartScreen và Mac bắt bấm "Open Anyway"; trang tải sẽ hướng dẫn. Tài khoản Apple Developer giá 99 USD mỗi năm; Windows cần chứng chỉ riêng |
| 5 | Có máy Mac chip Apple nào để thử không? | Coi như chưa có | GitHub Actions kiểm được cài, ghép và API, không kiểm được khay, quyền mạng và GPU thật |
| 6 | Đợt 3 chạy Flow không Docker? | Có | Đã thử chạy được. Máy đang dùng Docker thì hub nhận bản đang chạy, không cài đè |
| 7 | Model D3 | Không đưa vào repo | Là model riêng. Người khác không thấy mục này trên trang |
| 8 | Có cài, gỡ model và mời máy từ máy khác không? | Có, từ mọi máy trong LAN hoặc Tailscale | Đúng cách dùng thật. Tailscale đã mã hoá đường truyền. Trong LAN thì key đi không mã hoá: chấp nhận, không làm HTTPS |
| 9 | Năm model nhạc có phải xong mới phát hành 1 không? | Không | *Bài thử người lạ* chỉ cần model GGUF. Adapter nhạc cũ vẫn chạy trong lúc chờ |
| 10 | Có chấp nhận chạy file GGUF của người lạ khi chưa cách ly không? | Có, kèm lời nhắc cạnh nút cài | Đã từng có lỗ hổng khi đọc file GGUF. Cách ly tiến trình có GPU trên hai hệ máy là việc lớn; bản này ghim bản mới và nhắc người dùng |
| 11 | 9router không chạy được khi khoá hết gói thì sao? | Bỏ công tắc 9router, vẫn nhận bản tự cài | Gói này tự tải thêm phần mềm lúc chạy, nên hôm nay chạy được mà mai có thể hỏng |
| 12 | Có cho vào mà không cần key không? | Không | Chỉ bớt được một lần mở link, mà khách trong Wi-Fi hay trang web lạ sẽ ra lệnh được cho hub |
| 13 | Hub có tự cài hoặc cấu hình Tailscale không? | Không | Người dùng đã có Tailscale thì hub tự nhận ra. Chưa có thì vẫn chạy trong LAN |
| 14 | Máy chủ hỏng thì sao? | Bấm "Biến máy này thành máy chủ" trên một máy đã ghép; không tự thay | Máy chủ bật gần như 24/7 và có người bật lại. Tự thay cần ít nhất ba máy luôn bật để không sinh ra hai máy chủ |
| 15 | Nhiều chương trình cùng gọi một model thì ai trước? | Chia lượt, mỗi chương trình một việc; chưa có mức ưu tiên | Một chương trình gửi cả loạt việc không được chặn các chương trình khác |
| 16 | Flow và Muse lấy code từ đâu? | Đưa phần cần dùng vào repo này, giữ dòng bản quyền MIT | Hub không được phụ thuộc một repo khác. Đổi lại phải tự lấy các bản sửa từ bên đó |

## 6. Cách làm và luật của repo

- **Spec trước, test trước, code sau.** Đổi hành vi thì sửa spec trước, kể cả sửa nhỏ. Không đạt tiêu chí thì đưa số ra hỏi, không tự nới spec.
- **Không sửa code trên bản đang chạy.** Test không chạm hub thật, `~/.nats-lan` thật, tác vụ tự chạy thật hay mạng LAN thật.
- **Máy sạch để thử:** GitHub Actions `windows-latest` và `macos-latest` cho phần cài đặt và một model GGUF nhỏ. Phần GPU thử trên máy thật.
- **Repo này công khai.** Không đưa vào: token, key, tên máy thật, địa chỉ email, tài liệu nội bộ.
- **Phần mềm tải từ ngoài** đều ghim phiên bản và kiểm SHA-256. Ngoại lệ duy nhất là ego lite ở đợt 3, người dùng đồng ý riêng.
- Giữ nguyên API đang có. Phần mềm đang gọi hub không phải sửa gì.

## 7. Bắt đầu ở phiên làm việc mới

Mở phiên trong thư mục repo này, rồi nói: **"đọc KE-HOACH.md, làm đợt 1 và đợt 2"**.

Thứ tự đọc: file này, rồi `proposal.md`, `design.md`, `specs/`, `tasks.md` của đợt đang làm.

```powershell
openspec list                                # các đợt và tiến độ
openspec validate --all --strict             # spec hợp lệ
.\.venv\Scripts\python -m pytest -q tests    # toàn bộ test, cần nats-server trong PATH
```

Code nên đọc trước: `hub/worker.py` (nhận việc, VRAM), `hub/registry.py` (nhịp báo), `hub/pairing.py` (`host_setup`, `bundle`), `gateway/router.py` (`ROUTES`, `catalog`, `_route`), `adapters/muq_eval.py` (mẫu một model chạy trong tiến trình con). Danh sách file và mã băm của phần mềm phải tải nằm ở mục 3 trong `design.md` của đợt 1. Mẫu ứng dụng Tauri có khay hệ thống: `desktop/src-tauri/src/lib.rs` trong repo `muse-flow2api`.

## 8. Hội đồng đã đổi gì

Năm ghế đọc độc lập ngày 2026-12-26: hợp đồng dữ liệu, ứng dụng, an toàn, sự thật bên ngoài, người dùng và nghiệm thu. Những lỗi làm thiết kế cũ không chạy được hoặc mất an toàn, và cách spec mới xử lý:

| Lỗi trong bản cũ | Spec mới |
|---|---|
| Máy nào đã ghép cũng ghi được lệnh cài; mất kho lệnh thì mọi máy xoá sạch model | Chỉ xoá khi có lệnh gỡ đúng hub, đúng máy, đúng lần cài. Máy chủ giữ bản gốc ngoài NATS và tự khôi phục kho. (Chữ ký trên lệnh đã bỏ, xem dưới) |
| "Chỉ gọi huggingface.co" chặn luôn việc tải, vì file thật nằm ở CDN | Cho theo chuyển hướng tới `.hf.co`, kiểm từng bước, token không theo sang đó |
| Thư viện tải không tải tiếp và không kiểm mã băm | Tự tải bằng thư viện chuẩn |
| Gỡ rồi cài lại cùng tên thì việc cũ chạy trên model mới | Mỗi lần cài có mã, hàng đợi và thư mục riêng |
| Chưa nói lúc nào máy cũ nhường máy mới khi chuyển | Máy mới thử xong mới đổi phân công |
| Ảnh trong chat vượt giới hạn 1 MiB của NATS, làm ngắt cả kết nối | Thân lớn đi qua kho file |
| Máy chưa có model không hiện được trên trang; máy trùng tên ghi đè nhau | Nhịp báo riêng cho máy, mỗi máy một mã, `GET /v1/machines` ngay từ đợt 1 |
| Máy không GPU không cài được gì, mà CI lại đòi cài trên CPU | GGUF chạy được bằng CPU |
| Trên Mac, ứng dụng bị giết thì tiến trình con vẫn sống | Một tiến trình canh nhỏ dọn phần còn lại |
| Cửa sổ có thể mở nhầm chương trình khác chiếm cổng của router | Cửa sổ chỉ mở router do ứng dụng chạy |
| Nhận hub cũ có thể tạo lại chứng chỉ, làm mọi máy mất kết nối | Tách "dựng mới" và "nhận hub cũ"; nhận thì không sửa file nào có sẵn |
| Cách chạy 9router tự tải thêm gói và mở không cần key | Chạy thẳng server với gói đã khoá và key ngẫu nhiên; phải thử trước |

Bản viết lại sau đó được một người đọc mới soi thêm một lượt, tìm ra 15 lỗi (ví dụ: model đã gỡ có thể sống lại sau khi mất kho). Cả 15 đã sửa trong spec.

**Sửa theo nguyên tắc dễ dùng (2026-12-26).** Bỏ: key quản trị riêng, luật chỉ quản trị tại máy chủ, chữ ký trên lệnh, việc dừng cài khi không khoá được quyền file, token Hugging Face nhập ở từng máy. Thêm: link và mã QR đăng nhập, Tailscale, đổi tên máy từ xa, và bảng chốt chống nhầm ở `design.md` đợt 1 mục 12. Phần sửa này chưa có ai khác đọc lại.

Giữ dù nghe giống bảo mật, vì nó chống hỏng hoặc nhầm và người dùng không phải làm gì: chứng chỉ của hub (nhận đúng hub), mã băm (file tải không hỏng), không chạy code lạ trong repo model.

**Đề xuất không theo:** quyền nhận việc có thời hạn và điều tiết từng gói khi chat (cách đơn giản hơn đã đủ, đã thử trên NATS tạm); bỏ `setup.bat`, bỏ "Chuyển máy" (đã có trong kế hoạch bạn đặt ra).

**Chưa thử được, có task thử trước khi viết code:** dọn tiến trình trên Mac, Python rời trong thư mục chỉ đọc, chat qua NATS với `llama-server` thật, 9router khi khoá gói, ghép và đổi đường qua Tailscale giữa hai mạng, mọi thứ cần Mac thật.
