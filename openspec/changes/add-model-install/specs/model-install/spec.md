# Spec Delta

## Purpose

Biến một link Hugging Face thành một model gọi được trong LAN, hoặc nói rõ vì sao không được, mà người dùng không phải chạm vào máy sẽ chạy nó.

## ADDED Requirements

### Requirement: Cho biết kết quả trước khi tải
Hub SHALL nhận link hoặc tên model Hugging Face và trả lời trong vòng 15 giây: model chạy được không, chạy bằng cách nào, dung lượng phải tải, VRAM cần, giấy phép, và máy nào đủ điều kiện. Bước này MUST NOT tải trọng số.

#### Scenario: Model GGUF
- **WHEN** người dùng dán `https://huggingface.co/Qwen/Qwen3-8B-GGUF`
- **THEN** hub hiện các bản nén kèm dung lượng, chọn sẵn bản tốt nhất vừa với ít nhất một máy, và giấy phép `apache-2.0`

#### Scenario: Link tới một file cụ thể
- **WHEN** người dùng dán link tới một file `.gguf` trong repo
- **THEN** đúng file đó được chọn sẵn

#### Scenario: Model ngôn ngữ dạng gốc
- **WHEN** người dùng dán `Qwen/Qwen3-8B`
- **THEN** hub nói dạng này chưa chạy được và hiện các bản GGUF của nó để chọn

#### Scenario: Model có công thức
- **WHEN** người dùng dán link của một model có trong `recipes/`
- **THEN** hub nhận ra công thức và dùng số VRAM đã đo

#### Scenario: Loại chưa hỗ trợ
- **WHEN** người dùng dán một model hub không có cách chạy
- **THEN** hub nêu loại model, nói chưa hỗ trợ, và không có nút cài

#### Scenario: Link sai
- **WHEN** repo không tồn tại, là repo riêng tư, hoặc địa chỉ không thuộc `huggingface.co`
- **THEN** hub trả 422 với lý do, và không gọi tới địa chỉ nào ngoài `huggingface.co`

### Requirement: Giấy phép được nêu trước khi cài
Hub SHALL hiện giấy phép của model. Model cấm dùng thương mại hoặc không ghi giấy phép MUST có cảnh báo cạnh nút cài.

#### Scenario: Trọng số cấm dùng thương mại
- **WHEN** người dùng xem công thức `muq-eval`
- **THEN** trang nói một phần trọng số chỉ được dùng phi thương mại

### Requirement: Máy tự tải và tự kiểm
Sau khi người dùng bấm cài, máy được chọn SHALL tự tải, dựng môi trường và chạy thử một yêu cầu. Model MUST chỉ hiện là sẵn sàng khi lần chạy thử thành công.

#### Scenario: Cài xong
- **WHEN** một model GGUF nhỏ được cài trên một máy đủ điều kiện
- **THEN** trạng thái đi qua chờ, đang tải kèm phần trăm, đang chuẩn bị, đang thử, sẵn sàng; và model có trong `GET /v1/models`

#### Scenario: Mac chip Apple
- **WHEN** cùng model đó được cài trên một Mac chip Apple đủ bộ nhớ
- **THEN** nó chạy bằng GPU của Mac và gọi được như trên Windows

#### Scenario: Máy hoặc mạng ngắt giữa chừng
- **WHEN** máy khởi động lại khi đã tải được một nửa
- **THEN** nó tự tải tiếp, và phần đã tải không bị tải lại

#### Scenario: File hỏng
- **WHEN** một file tải về có mã băm khác với mã Hugging Face công bố
- **THEN** file đó bị xoá, model chuyển sang hỏng kèm tên file, và không được nạp

#### Scenario: Chạy thử hỏng
- **WHEN** model tải xong nhưng không nạp nổi
- **THEN** trạng thái là hỏng kèm lý do đọc được, model không nhận yêu cầu, và có nút thử lại

#### Scenario: Hai model cùng lúc trên một máy
- **WHEN** hai model được cài vào cùng một máy
- **THEN** chúng được tải lần lượt, và model đang chạy trên máy vẫn phục vụ

### Requirement: Không chạy code lạ
Hub MUST NOT chạy code lấy từ một repo Hugging Face do người dùng dán. Code riêng của model chỉ được chạy khi nằm trong `recipes/` và ghim phiên bản.

#### Scenario: Model đòi chạy code riêng
- **WHEN** repo được dán cần chạy code của tác giả và không có công thức
- **THEN** hub nói rõ lý do từ chối, và không có tuỳ chọn nào trên trang hay API để bỏ qua

#### Scenario: Tên file cố thoát khỏi thư mục
- **WHEN** danh sách file của repo có đường dẫn chứa `..` hoặc đường dẫn tuyệt đối
- **THEN** hub từ chối repo đó và không ghi file nào

### Requirement: Đúng phiên bản đã xem
Model được cài MUST là đúng phiên bản hub đã đọc lúc người dùng xem, kể cả khi tác giả vừa đẩy bản mới.

#### Scenario: Tác giả cập nhật repo giữa chừng
- **WHEN** repo có commit mới sau khi người dùng bấm cài
- **THEN** máy vẫn tải commit đã ghim

### Requirement: Model cần xin quyền
Với model phải xin quyền trên Hugging Face, hub SHALL nói cần làm gì. Token Hugging Face MUST được nhập và lưu trên chính máy sẽ tải, không gửi qua hub.

#### Scenario: Máy chưa có token
- **WHEN** người dùng xem một model cần xin quyền
- **THEN** trang nêu trang xin quyền và lệnh cần chạy trên máy đó

### Requirement: Gỡ và chuyển máy
Người dùng SHALL gỡ được model và chuyển nó sang máy khác từ trang quản lý. File của model MUST được xoá khỏi máy cũ sau khi không còn yêu cầu nào đang chạy.

#### Scenario: Gỡ model
- **WHEN** người dùng gỡ một model và xác nhận
- **THEN** model biến khỏi `GET /v1/models` trong vòng 30 giây và ổ đĩa của máy được trả lại

#### Scenario: Gỡ khi máy đang tắt
- **WHEN** model được gỡ lúc máy giữ nó đang tắt
- **THEN** máy tự xoá file khi bật lại, và không báo model đó nữa

#### Scenario: Chuyển máy
- **WHEN** người dùng chuyển model từ máy A sang máy B
- **THEN** A vẫn phục vụ cho tới khi B chạy thử thành công, rồi A mới xoá

### Requirement: Năm model nhạc cài được từ repo
Repo SHALL có công thức cho `moss-music`, `muq-eval`, `audiobox`, `clap-mood`, `music2emotion`. Cách gọi và dạng kết quả của chúng MUST giữ nguyên.

#### Scenario: Cài trên máy trống
- **WHEN** người dùng cài một trong năm model lên một máy chưa có gì
- **THEN** model chạy được mà không cần file nào ngoài repo và Hugging Face hoặc GitHub

#### Scenario: Máy đã dựng tay từ trước
- **WHEN** máy đã có thư mục của model đó với file khớp
- **THEN** hub nhận lại, không tải lại trọng số

#### Scenario: Kết quả không đổi
- **WHEN** cùng một bài nhạc được chấm bằng bản cũ và bản công thức
- **THEN** điểm của các model chấm điểm lệch không quá 0,01
