# Spec Delta

## Purpose

Dựng phần cấu hình của máy chủ an toàn ngay từ lần đầu, và không bao giờ làm hỏng một hub đang có.

## ADDED Requirements

### Requirement: Chạy lại không làm hỏng gì
Mở lại, cài đè hay cập nhật ứng dụng SHALL chỉ thêm phần còn thiếu. Token, key, chứng chỉ, cấu hình NATS và model đang có MUST còn nguyên từng byte.

#### Scenario: Cài đè lên bản đang chạy
- **WHEN** người dùng cài bản mới lên một hub đang chạy tốt
- **THEN** các máy đã ghép vẫn nối được bằng thông tin cũ

#### Scenario: Hub dựng tay từ trước
- **WHEN** máy có `nats.conf` tự viết và các tác vụ Windows đang chạy hub
- **THEN** ứng dụng hỏi trước khi nhận hub đó, không sửa `nats.conf`, và chỉ tắt chứ không xoá các tác vụ

### Requirement: Chỉ chạy công cụ đúng như đã ghim
Mỗi chương trình của bên thứ ba, dù đi kèm hay tải sau, MUST có phiên bản và mã SHA-256 ghi trong repo. File sai mã MUST bị xoá và không được giải nén hay chạy.

#### Scenario: File tải về bị thay
- **WHEN** máy tải trả về file có mã băm khác
- **THEN** việc đó dừng, nêu tên công cụ, và không file nào của nó được chạy

#### Scenario: Tải bị cắt ngang
- **WHEN** lần trước dừng giữa lúc đang tải một công cụ
- **THEN** lần này tải lại được và dùng được

### Requirement: Dừng sớm và nói rõ khi không chạy được
Trước khi tạo gì, ứng dụng SHALL kiểm cổng mạng, ổ đĩa và việc máy có đang thuộc hub khác không. Không đạt thì MUST nêu lý do và cách sửa.

#### Scenario: Cổng đã có phần mềm khác
- **WHEN** cổng 8131 do một chương trình không phải của hub giữ
- **THEN** màn hình nêu tên chương trình và số cổng, và chưa có file cấu hình nào được tạo

### Requirement: Hỏi quyền ít nhất và giải thích trước
Trên Windows, việc cài SHALL không cần quyền quản trị; chỉ máy chủ được hỏi một lần để mở cổng cho mạng con. Trên Mac, ứng dụng SHALL giải thích trước khi hệ thống hỏi quyền mạng cục bộ.

#### Scenario: Người dùng từ chối
- **WHEN** người dùng từ chối quyền
- **THEN** hub vẫn dùng được trên máy này, và giao diện nói máy khác chưa vào được kèm cách cấp quyền lại

#### Scenario: Lần sau
- **WHEN** quyền đã được cấp và ứng dụng mở lại hoặc cập nhật
- **THEN** không có hộp thoại quyền quản trị nào hiện ra

### Requirement: Mật khẩu của hub không bị lộ
Token và key SHALL được sinh ngẫu nhiên trên máy, ít nhất 32 byte, và chỉ tài khoản đó đọc được. Chúng MUST NOT hiện trên màn hình khi chưa được yêu cầu, và không nằm trong nhật ký, dòng lệnh của tiến trình hay địa chỉ trang.

#### Scenario: Tìm trong nhật ký và danh sách tiến trình
- **WHEN** đem các giá trị bí mật đi tìm trong nhật ký, tham số tiến trình và lịch sử của cửa sổ
- **THEN** không tìm thấy giá trị nào

#### Scenario: Cài mới
- **WHEN** hub được dựng lần đầu
- **THEN** NATS từ chối mọi kết nối không mã hoá

### Requirement: Hai mức quyền
Hub SHALL có key để gọi AI và key quản trị. Key quản trị gọi được mọi đường dẫn; key gọi AI MUST bị từ chối ở các đường dẫn làm thay đổi hub.

#### Scenario: Phần mềm thường gọi đường dẫn quản trị
- **WHEN** một yêu cầu mang key gọi AI tới đường dẫn quản trị
- **THEN** hub trả 403 và không thay đổi gì

#### Scenario: Phần mềm đang dùng key cũ
- **WHEN** phần mềm đã tích hợp từ trước gọi hub bằng key đang có
- **THEN** mọi thứ nó gọi được trước đây vẫn gọi được

### Requirement: Hub trống vẫn dễ hiểu
Khi chưa có model và dịch vụ nào, giao diện SHALL chỉ ra việc nên làm tiếp. Dịch vụ chưa bao giờ được cài MUST hiện là "chưa cài", không phải là lỗi.

#### Scenario: Vừa cài xong
- **WHEN** người dùng mở giao diện lần đầu
- **THEN** mục "Cần chú ý" không báo lỗi nào về 9router, Muse, Flow hay D3
