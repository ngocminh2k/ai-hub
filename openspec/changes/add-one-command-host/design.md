# Thiết kế

## Context

Hub đã có bốn tiến trình riêng: NATS, registry, router, worker. Mỗi cái chạy bằng một tác vụ Windows qua `run-loop.ps1` (tự chạy lại khi thoát, dừng tác vụ là dừng hết). Phần này chạy ổn, giữ nguyên. Cái thiếu là bước dựng chúng lên từ con số không: hôm nay người vận hành làm tay.

## Goals / Non-Goals

**Goals:** một lần bấm là chạy; chạy lại bao nhiêu lần cũng an toàn; không cần Python, Git, winget hay Docker cài sẵn.

**Non-Goals:** trình giám sát tiến trình mới, bộ cài `.msi`, tự cập nhật ngầm.

## Decisions

### 1. `uv` là thứ duy nhất phải có trước
`setup.ps1` tải `uv.exe` (khoảng 16 MB) theo `tools.json`, rồi `uv` tải Python 3.13 và dựng `.venv`. `uv` cũng là thứ đợt 2 dùng để dựng môi trường riêng cho từng model.
Đã cân nhắc: cài Python bằng winget như `join.ps1` đang làm. Bỏ, vì máy không có winget thì tắc, và để lại một Python trên máy người dùng. `join.ps1` chuyển sang cùng cách này.

### 2. Một danh sách công cụ, một hàm tải
`tools.json` ghi cho mỗi công cụ: phiên bản, địa chỉ, SHA-256, file chạy bên trong. `hub/tools.py` có một hàm `ensure(tên)` trả về đường dẫn: có rồi thì dùng, chưa có thì tải vào `.tools/<tên>-<phiên bản>/`, kiểm mã băm rồi mới giải nén. Tải vào thư mục tạm rồi đổi tên, nên mất điện giữa chừng không để lại công cụ hỏng.
`setup.ps1` tự đọc `tools.json` cho riêng `uv`, vì lúc đó chưa có Python.

### 3. `hub init` không bao giờ ghi đè
Mỗi file trong `~\.nats-lan` chỉ được tạo khi chưa có. Có `nats.conf` cũ thì giữ nguyên, kể cả khi nó còn nhận kết nối không mã hoá. Cài mới thì TLS bắt buộc ngay từ đầu. Dùng lại `host_setup` cho chứng chỉ.

### 4. Hai key
`router-key.txt` để gọi AI, `admin-key.txt` để đổi cấu hình hub (đợt 2 dùng). Key quản trị gọi được mọi thứ key thường gọi được, nên trang quản lý chỉ cần một key.

### 5. Tường lửa là bước duy nhất cần quyền quản trị
Tác vụ đăng ký cho chính người dùng thì không cần quyền. Luật tường lửa cần: `setup.ps1` mở đúng một hộp thoại UAC cho một lệnh. Từ chối thì hub vẫn chạy trên máy này, và màn hình nêu lệnh để chạy sau.
Các cổng trả lời cho máy khác: 4222, 8131, 8132 (TCP) và 5353 (UDP), chỉ trong mạng con.

### 6. Gói code cho máy mới không dựa vào Git
Có Git thì giữ cách cũ. Không có thì lấy các file đuôi `.py`, `.ps1`, `.json`, `.txt` trong danh sách cố định, bỏ `__pycache__`. Lý do ban đầu dùng Git là để file riêng tư nằm lạc không lọt vào gói; lọc theo đuôi và thư mục giữ được phần lớn ý đó, nên file `*.env`, `*.log`, `*.key`, `*.pem` không bao giờ được vào.

### 7. Worker không có model vẫn chạy
`--adapters auto` mà không thấy adapter nào thì worker vẫn nối hub và chờ. `join.ps1` luôn tạo tác vụ worker.

### 8. Đưa key cho người dùng
Cuối bước cài, key quản trị được chép vào clipboard và màn hình nói "đã chép, dán vào ô đăng nhập", kèm đường dẫn file. Key không được in ra màn hình, không nằm trong địa chỉ trang.

## Risks / Trade-offs

- [Phần mềm diệt virus chặn file `.exe` tải về] → nêu rõ file nào bị chặn; cho phép tự đặt file vào `.tools/`, vẫn kiểm mã băm.
- [Cổng 4222 hoặc 8131 đã có phần mềm khác] → kiểm trước khi tạo gì, nêu tên tiến trình rồi dừng.
- [GitHub Actions không có GPU] → chỉ kiểm phần cài và chạy bằng CPU ở đó; GPU kiểm trên máy thật.
- [Đường dẫn có dấu tiếng Việt hoặc khoảng trắng] → có trong scenario, vì trước đây đã từng hỏng ở đây.

## Migration Plan

Máy chủ đang chạy: chép code mới vào thư mục đang dùng, chạy `setup.bat`. Tác vụ trùng tên được cập nhật lệnh, file cấu hình giữ nguyên. Quay lại: chép code cũ, khởi động lại các tác vụ.

## Open Questions

Không có câu hỏi nào làm đổi thứ sẽ được xây.
