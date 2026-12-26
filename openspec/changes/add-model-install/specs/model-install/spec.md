# Spec Delta

## Purpose

Biến một link Hugging Face thành một model gọi được trong LAN, hoặc nói rõ vì sao không được, mà người dùng không phải chạm vào máy sẽ chạy nó.

## ADDED Requirements

### Requirement: Cho biết kết quả trước khi tải
Hub SHALL nhận link hoặc tên model Hugging Face và trả lời trong vòng 15 giây: model chạy được không, chạy bằng cách nào, dung lượng phải tải, VRAM cần, giấy phép, và máy nào đủ điều kiện. Bước này MUST NOT tải trọng số.

#### Scenario: Model GGUF
- **WHEN** người dùng dán `https://huggingface.co/Qwen/Qwen3-8B-GGUF`
- **THEN** hub hiện các bản nén kèm dung lượng và VRAM cần, chọn sẵn bản lớn nhất vừa với ít nhất một máy có GPU, và giấy phép `apache-2.0`

#### Scenario: Model chia nhiều phần
- **WHEN** repo có bản nén gồm nhiều file `-00001-of-00003.gguf`
- **THEN** chúng hiện là một lựa chọn với tổng dung lượng, và cài thì tải đủ các phần

#### Scenario: Link tới một file cụ thể
- **WHEN** người dùng dán link tới một file `.gguf` trong repo
- **THEN** đúng file đó được chọn sẵn

#### Scenario: Model ngôn ngữ dạng gốc
- **WHEN** người dùng dán `Qwen/Qwen3-8B`
- **THEN** hub nói dạng này chưa chạy được và hiện các bản GGUF của nó để chọn, không lẫn dạng khác

#### Scenario: Model có công thức
- **WHEN** người dùng dán link của một model có trong `recipes/`
- **THEN** hub nhận ra công thức và dùng số VRAM đã đo

#### Scenario: Loại chưa hỗ trợ
- **WHEN** người dùng dán một model hub không có cách chạy
- **THEN** hub nêu loại model, nói chưa hỗ trợ, và không có nút cài

#### Scenario: Link sai
- **WHEN** repo không tồn tại, là repo riêng tư, hoặc địa chỉ không thuộc `huggingface.co`
- **THEN** hub trả 422 với lý do, và địa chỉ người dùng dán không bao giờ được mở trực tiếp

#### Scenario: Hugging Face không trả lời
- **WHEN** không tới được Hugging Face hoặc bị giới hạn số lần gọi
- **THEN** hub trả 502 nói rõ là do phía Hugging Face hoặc mạng, trong vòng 15 giây

### Requirement: Giấy phép được nêu trước khi cài
Hub SHALL hiện giấy phép của model. Model cấm dùng thương mại hoặc không ghi giấy phép MUST có cảnh báo cạnh nút cài. Tên tác giả repo và lời nhắc chỉ cài từ nguồn tin được SHALL hiện cùng chỗ.

#### Scenario: Trọng số cấm dùng thương mại
- **WHEN** người dùng xem công thức `muq-eval`
- **THEN** trang nói một phần trọng số chỉ được dùng phi thương mại

### Requirement: Máy tự tải và tự kiểm
Sau khi người dùng bấm cài, máy được chọn SHALL tự tải, dựng môi trường và chạy thử một yêu cầu. Model MUST chỉ hiện là sẵn sàng khi lần chạy thử thành công.

#### Scenario: Cài xong
- **WHEN** một model GGUF nhỏ được cài trên một máy đủ điều kiện
- **THEN** trạng thái đi qua chờ, đang tải kèm phần trăm, đang chuẩn bị, đang thử, sẵn sàng; và model có trong `GET /v1/models`

#### Scenario: Lần cài đầu trên một máy
- **WHEN** máy chưa có bộ chạy model
- **THEN** bộ chạy được tải cùng lúc cài, trang nói đang tải bộ chạy kèm phần trăm, và người dùng không phải cài thêm gì

#### Scenario: Máy không có GPU
- **WHEN** một model GGUF nhỏ được cài trên máy không có GPU nhưng đủ RAM
- **THEN** nó chạy bằng CPU, và trang nói trước là sẽ chậm hơn nhiều

#### Scenario: Mac chip Apple
- **WHEN** cùng model đó được cài trên một Mac chip Apple đủ bộ nhớ
- **THEN** nó chạy bằng GPU của Mac và gọi được như trên Windows

#### Scenario: Máy hoặc mạng ngắt giữa chừng
- **WHEN** máy khởi động lại khi đã tải được một nửa
- **THEN** nó tự tải tiếp, và phần đã tải không bị tải lại

#### Scenario: Ổ đĩa đầy khi đang tải
- **WHEN** ổ đĩa còn dưới 10 GB giữa lúc tải
- **THEN** việc tải dừng, trang nêu máy và số còn thiếu, phần đã tải được giữ, và thử lại thì tải tiếp

#### Scenario: Chuyển hướng ra ngoài Hugging Face
- **WHEN** một lần tải bị chuyển hướng tới địa chỉ không phải HTTPS của Hugging Face
- **THEN** việc tải dừng, và token không được gửi tới địa chỉ nào ngoài `huggingface.co`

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
- **WHEN** file cần tải có đường dẫn chứa `..`, đường dẫn tuyệt đối, hoặc tên thiết bị Windows như `CON`
- **THEN** hub từ chối repo đó và không ghi file nào

### Requirement: Đúng phiên bản đã xem
Model được cài MUST là đúng phiên bản hub đã đọc lúc người dùng xem, kể cả khi tác giả vừa đẩy bản mới.

#### Scenario: Tác giả cập nhật repo giữa chừng
- **WHEN** repo có commit mới sau khi người dùng bấm cài
- **THEN** máy vẫn tải commit đã ghim

### Requirement: Model cần xin quyền
Với model phải xin quyền trên Hugging Face, hub SHALL nói cần làm gì. Token Hugging Face SHALL chỉ phải nhập một lần, trên trang, cho mọi máy. Nó MUST NOT hiện lại sau khi lưu và MUST NOT nằm trong nhật ký.

#### Scenario: Chưa có token
- **WHEN** người dùng xem một model cần xin quyền khi hub chưa có token
- **THEN** trang nêu nơi xin quyền và có ô nhập token ngay tại đó, không bắt gõ lệnh nào

#### Scenario: Đã có token
- **WHEN** hub đã có token được cấp quyền và model được cài vào một máy chưa từng tải model loại này
- **THEN** máy đó tải được mà không ai phải đến nhập gì

### Requirement: Gỡ và chuyển máy
Người dùng SHALL gỡ được model và chuyển nó sang máy khác từ trang quản lý. File của model MUST được xoá khỏi máy cũ sau khi không còn yêu cầu nào đang chạy.

#### Scenario: Gỡ model
- **WHEN** người dùng gỡ một model và xác nhận
- **THEN** model biến khỏi `GET /v1/models` trong vòng 30 giây và ổ đĩa của máy được trả lại

#### Scenario: Còn việc trong hàng đợi
- **WHEN** model bị gỡ khi còn việc chưa chạy
- **THEN** hỏi kết quả các việc đó nhận trạng thái hỏng với lý do model đã bị gỡ

#### Scenario: Cài lại cùng tên
- **WHEN** người dùng gỡ một model rồi cài model khác với đúng tên đó
- **THEN** không việc nào của lần cài trước chạy trên model mới

#### Scenario: Gỡ rồi cài lại khi máy đang tắt
- **WHEN** model bị gỡ rồi cài lại cùng tên trên cùng máy, trong lúc máy đó tắt suốt
- **THEN** khi bật lại, máy cài bản mới từ đầu và xoá bản cũ, không dùng lẫn file

#### Scenario: Gỡ khi máy đang tắt
- **WHEN** model được gỡ lúc máy giữ nó đang tắt
- **THEN** máy tự xoá file khi bật lại, và không báo model đó nữa

#### Scenario: Chuyển máy
- **WHEN** người dùng chuyển model từ máy A sang máy B
- **THEN** A vẫn phục vụ cho tới khi B chạy thử thành công, rồi A mới xoá; việc đang chờ được chạy ở B

#### Scenario: Máy mới hỏng khi đang chuyển
- **WHEN** B tải hoặc chạy thử không thành công
- **THEN** A tiếp tục phục vụ, trang nêu lỗi của B, và người dùng thử lại hoặc huỷ được

#### Scenario: Chuyển khỏi máy đang tắt
- **WHEN** A đang tắt và người dùng chuyển model sang B
- **THEN** B phục vụ sau khi chạy thử thành công, và A khi bật lại tự xoá mà không nhận việc nào

#### Scenario: Chuyển đi rồi chuyển về ngay
- **WHEN** model vừa chuyển từ B sang A, và người dùng chuyển lại về B khi B chưa dọn xong
- **THEN** A phục vụ cho tới khi B báo sẵn sàng cho đúng lần chuyển này

### Requirement: Năm model nhạc cài được từ repo
Repo SHALL có công thức cho `moss-music`, `muq-eval`, `audiobox`, `clap-mood`, `music2emotion`. Cách gọi và dạng kết quả của chúng MUST giữ nguyên.

#### Scenario: Cài trên máy trống
- **WHEN** người dùng cài một trong năm model lên một máy chưa có gì
- **THEN** model chạy được mà không cần file nào ngoài repo và Hugging Face hoặc GitHub

#### Scenario: Máy đã dựng tay từ trước
- **WHEN** máy đã có thư mục của model đó với file khớp
- **THEN** người dùng bấm một nút để hub quản lý nó, và trọng số không bị tải lại

#### Scenario: Còn máy chưa cập nhật
- **WHEN** một máy khác vẫn chạy cùng model đó bằng worker bản cũ
- **THEN** hub chưa cho chuyển sang quản lý, và nêu tên máy cần cập nhật

#### Scenario: Kết quả không đổi
- **WHEN** cùng một bài nhạc được chấm bằng bản cũ và bản công thức
- **THEN** điểm của các model chấm điểm lệch không quá 0,01
