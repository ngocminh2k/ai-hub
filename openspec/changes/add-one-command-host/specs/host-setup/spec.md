# Spec Delta

## Purpose

Đưa một máy Windows từ thư mục vừa giải nén tới một hub đang chạy, bằng một file, và giữ cho nó cập nhật, kiểm tra và gỡ được.

## ADDED Requirements

### Requirement: Một file để cài
`setup.bat` SHALL dựng hub hoàn chỉnh trên Windows 10 hoặc 11 bản 64-bit chưa có Python, Git, Docker, Node hay NATS, mà không bắt người dùng gõ gì. Khi xong, trang quản lý MUST tự mở trong trình duyệt.

#### Scenario: Máy sạch, bản ZIP
- **WHEN** người dùng giải nén ZIP của repo trên một máy sạch có mạng và chạy `setup.bat`
- **THEN** trang quản lý mở ra và đăng nhập được, `GET /v1/models` trả 200, và máy đó có trong danh sách máy

#### Scenario: Thư mục có dấu và khoảng trắng
- **WHEN** repo nằm trong thư mục như `C:\Phần mềm\ai hub`
- **THEN** cài xong giống như ở thư mục thường

#### Scenario: Sau khi khởi động lại máy
- **WHEN** người dùng khởi động lại Windows và đăng nhập
- **THEN** hub tự chạy lại trong vòng 60 giây mà không hiện cửa sổ nào

### Requirement: Chạy lại không làm hỏng gì
Chạy lại `setup.bat` SHALL cập nhật chương trình và sửa phần thiếu. Token, key, chứng chỉ, cấu hình NATS và model đang có MUST còn nguyên từng byte.

#### Scenario: Chạy lần hai
- **WHEN** `setup.bat` chạy lần nữa trên một hub đang chạy tốt
- **THEN** các máy đã ghép vẫn nối được bằng thông tin cũ, và không có tác vụ nào bị nhân đôi

#### Scenario: Lần trước bị cắt ngang
- **WHEN** lần cài trước dừng giữa lúc đang tải một công cụ
- **THEN** lần chạy này tải lại công cụ đó và cài xong

#### Scenario: Hub dựng tay từ trước
- **WHEN** máy đã có `nats.conf` do người dùng tự viết
- **THEN** file đó không bị sửa, và hub chạy với nó

### Requirement: Chỉ chạy công cụ đúng như đã ghim
Mỗi chương trình tải từ Internet MUST có phiên bản và mã SHA-256 ghi trong repo. File sai mã MUST bị xoá và không được giải nén hay chạy.

#### Scenario: File tải về bị thay
- **WHEN** máy tải trả về file có mã băm khác
- **THEN** việc cài dừng, nêu tên công cụ, và không file nào của nó được chạy

### Requirement: Dừng sớm và nói rõ khi không cài được
Trước khi thay đổi gì trên máy, `setup.bat` SHALL kiểm hệ điều hành, cổng mạng và ổ đĩa. Không đạt thì MUST dừng với lý do và cách sửa.

#### Scenario: Cổng đã có phần mềm khác
- **WHEN** cổng 8131 do một chương trình không phải của hub giữ
- **THEN** màn hình nêu tên chương trình và số cổng, và chưa có file hay tác vụ nào được tạo

#### Scenario: Máy này đang là worker của hub khác
- **WHEN** máy đã ghép vào một hub khác
- **THEN** lệnh cài dừng và nói cách tách khỏi hub kia

### Requirement: Cần quyền quản trị tối đa một lần
Việc cài SHALL chạy trong cửa sổ thường. Chỉ luật tường lửa được phép hỏi quyền quản trị, một lần, và chỉ mở cổng cho mạng con hiện tại.

#### Scenario: Người dùng từ chối
- **WHEN** người dùng bấm "No" ở hộp thoại quyền quản trị
- **THEN** hub vẫn chạy và dùng được trên máy này, và màn hình nêu lệnh mở cổng để chạy sau

#### Scenario: Lần cài thứ hai
- **WHEN** luật tường lửa đã có
- **THEN** không có hộp thoại nào hiện ra

### Requirement: Mật khẩu của hub không bị lộ
Token và key SHALL được sinh ngẫu nhiên trên máy, ít nhất 32 byte, và chỉ tài khoản Windows đó đọc được. Chúng MUST NOT hiện trên màn hình, trong nhật ký hay trong địa chỉ trang.

#### Scenario: Xem lại toàn bộ màn hình và nhật ký sau khi cài
- **WHEN** đem các giá trị bí mật đi tìm trong mọi thứ `setup.bat` đã in và ghi nhật ký
- **THEN** không tìm thấy giá trị nào

#### Scenario: Cài mới
- **WHEN** hub được cài lần đầu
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
Khi chưa có model và dịch vụ nào, trang quản lý SHALL chỉ ra việc nên làm tiếp. Dịch vụ chưa bao giờ được cài MUST hiện là "chưa cài", không phải là lỗi.

#### Scenario: Vừa cài xong
- **WHEN** người dùng mở trang lần đầu
- **THEN** mục "Cần chú ý" không báo lỗi nào về 9router, Muse, Flow hay D3

### Requirement: Gỡ được
`setup.bat -Uninstall` SHALL dừng hub, xoá các tác vụ và luật tường lửa của nó. Model, token và key MUST được giữ lại, và màn hình nói chúng nằm ở đâu.

#### Scenario: Gỡ rồi cài lại
- **WHEN** người dùng gỡ rồi chạy lại `setup.bat`
- **THEN** các máy đã ghép nối lại được mà không cần mời lại
