# Spec Delta

## Purpose

Cho người dùng có tạo ảnh, tạo video và chat qua nhà cung cấp trên mạng mà chỉ cần tải repo hub, bằng công tắc trên trang quản lý.

## ADDED Requirements

### Requirement: Một công tắc để có dịch vụ
Trang quản lý SHALL liệt kê các dịch vụ đi kèm và cho bật từng cái. Bật SHALL tự tải, cài, chạy và nối dịch vụ với hub, không cần Docker, Node, Git hay Python cài sẵn.

#### Scenario: Bật Google Flow trên máy sạch
- **WHEN** người dùng bật Google Flow trên máy chủ không có Docker và đồng ý cài ego lite
- **THEN** dịch vụ chạy, và `flow-image` có trong `GET /v1/models`

#### Scenario: Bật 9router
- **WHEN** người dùng bật 9router
- **THEN** dịch vụ chạy, và model của nó có trong `GET /v1/models` sau khi người dùng đăng nhập một nhà cung cấp

#### Scenario: Theo dõi lúc cài
- **WHEN** dịch vụ đang được cài
- **THEN** trang cho biết đang ở bước nào, và rời trang rồi quay lại vẫn thấy đúng bước

#### Scenario: Cài hỏng
- **WHEN** một bước cài không thành công
- **THEN** trang nêu bước hỏng và lý do, có nút thử lại, và phần còn lại của hub chạy bình thường

### Requirement: Dẫn từng bước cho việc phải làm tay
Với việc chỉ con người làm được, trang SHALL liệt kê từng việc theo thứ tự, kèm trạng thái đọc từ dịch vụ. Hub MUST NOT hỏi hay lưu mật khẩu Google hoặc mật khẩu nhà cung cấp.

#### Scenario: Chưa đăng nhập Google Flow
- **WHEN** Flow đang chạy nhưng chưa có tài khoản nào đăng nhập
- **THEN** trang nêu việc cần làm tiếp theo, và `flow-image` hiện là chưa dùng được kèm lý do

#### Scenario: Làm xong việc
- **WHEN** người dùng đăng nhập xong
- **THEN** việc đó được đánh dấu xong trong vòng 60 giây mà không cần tải lại trang

### Requirement: Không đụng bản người dùng đang có
Khi dịch vụ đã chạy trên máy do người dùng tự cài, hub SHALL dùng bản đó. Hub MUST NOT cài đè, dừng, sửa hay gỡ nó.

#### Scenario: Flow đang chạy trong Docker
- **WHEN** hub được cài trên máy đã chạy `muse-flow2api` bằng Docker
- **THEN** trang ghi là đang dùng bản của người dùng, và không có nút gỡ

#### Scenario: Cổng do phần mềm khác giữ
- **WHEN** cổng của dịch vụ do một phần mềm khác giữ
- **THEN** việc bật dừng lại và nêu tên phần mềm cùng số cổng

### Requirement: Chỉ cài thứ đã ghim
Hub SHALL chỉ cài được các dịch vụ có tên trong danh sách của repo, đúng phiên bản và mã băm đã ghi. API MUST NOT nhận địa chỉ tải hay câu lệnh từ người gọi, và MUST cần key quản trị.

#### Scenario: Tên lạ
- **WHEN** có yêu cầu bật một dịch vụ không có trong danh sách
- **THEN** hub trả 404 và không tải gì

#### Scenario: Key thường
- **WHEN** một phần mềm dùng key gọi AI để bật dịch vụ
- **THEN** hub trả 403

### Requirement: Dịch vụ chỉ nghe trên máy chủ
Dịch vụ do hub cài MUST chỉ nhận kết nối từ chính máy chủ. Máy khác dùng nó qua hub và key của hub.

#### Scenario: Máy khác gọi thẳng
- **WHEN** một máy trong LAN nối thẳng vào cổng của Flow hoặc 9router do hub cài
- **THEN** không nối được

### Requirement: Tắt và cập nhật không mất dữ liệu
Tắt dịch vụ SHALL dừng nó và giữ dữ liệu. Cập nhật SHALL giữ tài khoản, thiết lập và file đã tạo; bản mới không chạy được thì hub MUST quay về bản cũ.

#### Scenario: Tắt rồi bật lại
- **WHEN** người dùng tắt Google Flow rồi bật lại
- **THEN** các profile đã chọn vẫn còn, và không phải tải lại

#### Scenario: Bản mới hỏng
- **WHEN** bản mới không trả lời sau khi cập nhật
- **THEN** bản cũ chạy lại và trang nói cập nhật không thành công
