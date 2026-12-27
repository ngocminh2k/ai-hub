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

#### Scenario: Chưa đồng ý phần mềm bên thứ ba
- **WHEN** bật Google Flow cần cài ego lite mà người dùng chưa đồng ý
- **THEN** không có gì được cài, và trang nói phần mềm đó là gì, của ai

#### Scenario: Hub chạy không có ứng dụng
- **WHEN** hub chạy bằng tác vụ Windows cũ và người dùng bật 9router
- **THEN** hub nói cần chuyển sang ứng dụng AI Hub, và không cài gì

#### Scenario: Hai yêu cầu Flow cùng lúc
- **WHEN** một yêu cầu tạo ảnh tới khi Flow đang làm việc khác
- **THEN** nó chờ tới lượt trong hạn của nó, và hết hạn thì báo bận và nói chưa tạo gì

#### Scenario: Đang dùng bản riêng
- **WHEN** Google Flow của hub đang tắt
- **THEN** `flow-*` vẫn được chuyển tới bản người dùng tự cài như trước

### Requirement: Dẫn từng bước cho việc phải làm tay
Với việc chỉ con người làm được, trang SHALL liệt kê từng việc theo thứ tự, kèm trạng thái đọc từ dịch vụ. Hub MUST NOT hỏi hay lưu mật khẩu Google hoặc mật khẩu nhà cung cấp.

#### Scenario: Chưa đăng nhập Google Flow
- **WHEN** Flow đang chạy nhưng chưa có tài khoản nào đăng nhập
- **THEN** trang nêu việc cần làm tiếp theo, và `flow-image` hiện là chưa dùng được kèm lý do

#### Scenario: Mở trang từ máy khác
- **WHEN** người dùng xem việc phải làm tay từ một máy không phải máy chủ
- **THEN** trang nêu tên máy chủ cần tới để đăng nhập, và không đưa link không mở được từ đây

#### Scenario: Làm xong việc
- **WHEN** người dùng đăng nhập xong và bấm "Kiểm tra"
- **THEN** việc đó được đánh dấu xong mà không cần tải lại trang, và không tạo ảnh hay video nào

### Requirement: Không đụng bản người dùng đang có
Khi dịch vụ đã chạy trên máy do người dùng tự cài, hub SHALL dùng bản đó. Hub MUST NOT cài đè, dừng, sửa hay gỡ nó.

#### Scenario: Flow đang chạy trong Docker
- **WHEN** hub được cài trên máy đã chạy `muse-flow2api` bằng Docker
- **THEN** hub dùng tiếp bản đó tới khi người dùng bật Google Flow của hub, và không bao giờ dừng hay sửa nó

#### Scenario: Cổng do phần mềm khác giữ
- **WHEN** cổng của dịch vụ do một phần mềm khác giữ
- **THEN** việc bật dừng lại và nêu tên phần mềm cùng số cổng

### Requirement: Chỉ cài thứ đã ghim
Hub SHALL chỉ cài được các dịch vụ có tên trong danh sách của repo, đúng phiên bản và mã băm đã ghi. Dịch vụ MUST NOT tự tải thêm code khi cài hay khi chạy. Ngoại lệ duy nhất là ego lite, do người dùng đồng ý riêng. API MUST NOT nhận địa chỉ tải hay câu lệnh từ người gọi, và MUST cần key của hub.

#### Scenario: Tên lạ
- **WHEN** có yêu cầu bật một dịch vụ không có trong danh sách
- **THEN** hub trả 404 và không tải gì

#### Scenario: Không có key
- **WHEN** một yêu cầu bật dịch vụ không có key đúng
- **THEN** hub trả 401

#### Scenario: Chạy khi không có Internet
- **WHEN** 9router đã cài xong và máy mất Internet trước lần chạy đầu
- **THEN** 9router vẫn khởi động được

### Requirement: Dịch vụ chỉ nghe trên máy chủ
Dịch vụ do hub cài MUST chỉ nhận kết nối từ chính máy chủ. Máy khác dùng nó qua hub và key của hub.

#### Scenario: Máy khác gọi thẳng
- **WHEN** một máy trong LAN nối thẳng vào cổng của Flow hoặc 9router do hub cài
- **THEN** không nối được

#### Scenario: Trang web lạ trên máy chủ
- **WHEN** một chương trình hoặc trang web trên máy chủ gọi thẳng 9router do hub cài mà không có key
- **THEN** 9router trả 401

#### Scenario: Mật khẩu mặc định
- **WHEN** dịch vụ vừa được cài
- **THEN** không mật khẩu hay key nào của nó là giá trị mặc định của nhà phát hành, và không giá trị nào nằm trong nhật ký

### Requirement: Tắt và cập nhật không mất dữ liệu
Tắt dịch vụ SHALL dừng nó và giữ dữ liệu. Cập nhật SHALL giữ tài khoản, thiết lập và file đã tạo; bản mới không chạy được thì hub MUST quay về bản cũ.

#### Scenario: Tắt rồi bật lại
- **WHEN** người dùng tắt Google Flow rồi bật lại
- **THEN** các profile đã chọn vẫn còn, và không phải tải lại

#### Scenario: Bản mới hỏng
- **WHEN** bản mới không trả lời sau khi cập nhật
- **THEN** bản cũ chạy lại với tài khoản và thiết lập như trước khi cập nhật, ảnh và video đã tạo còn đủ, và trang nói cập nhật không thành công

#### Scenario: Mất điện giữa lúc cập nhật
- **WHEN** máy tắt khi đang cập nhật một dịch vụ
- **THEN** lần khởi động sau quay về bản cũ, không mất dữ liệu
