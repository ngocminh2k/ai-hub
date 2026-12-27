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
- **THEN** ứng dụng hỏi trước khi nhận hub đó, không sửa file cấu hình nào đang có, và chỉ tắt chứ không xoá các tác vụ

#### Scenario: Cấu hình cũ thiếu một nửa
- **WHEN** máy có `nats.conf` và `hub-cert.pem` nhưng không có `hub-key.pem`
- **THEN** ứng dụng dừng, nêu file thiếu, và không tạo chứng chỉ mới

#### Scenario: Nhận hub cũ không thành công
- **WHEN** hub không sẵn sàng trong 60 giây sau khi các tác vụ cũ đã tắt
- **THEN** tiến trình của ứng dụng dừng hết, rồi các tác vụ được bật lại đúng trạng thái trước đó, và hub cũ phục vụ lại

#### Scenario: Dựng mới bị cắt ngang
- **WHEN** máy tắt giữa lúc dựng hub lần đầu
- **THEN** lần mở sau dựng được từ đầu, không vướng file dở dang

### Requirement: Chỉ chạy công cụ đúng như đã ghim
Mỗi chương trình của bên thứ ba, dù đi kèm hay tải sau, MUST có phiên bản và mã SHA-256 ghi trong repo. File sai mã MUST bị xoá và không được giải nén hay chạy.

#### Scenario: File tải về bị thay
- **WHEN** máy tải trả về file có mã băm khác
- **THEN** việc đó dừng, nêu tên công cụ, và không file nào của nó được chạy

#### Scenario: File nén cố ghi ra ngoài
- **WHEN** file nén có mục mang đường dẫn tuyệt đối hoặc `..`
- **THEN** nó bị từ chối và không file nào được ghi ra ngoài thư mục công cụ

#### Scenario: Tải bị cắt ngang
- **WHEN** lần trước dừng giữa lúc đang tải một công cụ
- **THEN** lần này tải lại được và dùng được

### Requirement: Dừng sớm và nói rõ khi không chạy được
Trước khi tạo gì, ứng dụng SHALL kiểm cổng mạng, ổ đĩa và việc máy có đang thuộc hub khác không. Không đạt thì MUST nêu lý do và cách sửa.

#### Scenario: Cổng đã có phần mềm khác
- **WHEN** cổng 8131 do một chương trình không phải của hub giữ
- **THEN** màn hình nêu tên chương trình và số cổng, và chưa có file cấu hình nào được tạo

### Requirement: Hỏi quyền ít nhất và giải thích trước
Trên Windows, việc cài SHALL không cần quyền quản trị; chỉ máy chủ được hỏi một lần để mở cổng cho mạng con và Tailscale, và MUST hỏi trước khi mở cổng nào. Trên Mac, ứng dụng SHALL giải thích trước khi hệ thống hỏi quyền mạng cục bộ.

#### Scenario: Người dùng từ chối
- **WHEN** người dùng từ chối quyền
- **THEN** hub chỉ nghe trên chính máy này và vẫn dùng được ở đó, giao diện nói máy khác chưa vào được kèm cách cấp quyền lại, và Windows không tự hiện hộp thoại tường lửa

#### Scenario: Mac không thấy hub
- **WHEN** Mac không tìm thấy hub trong mạng
- **THEN** màn hình nêu cả hai khả năng, chưa cấp quyền mạng cục bộ hoặc hub không chạy, và chỉ chỗ bật quyền

#### Scenario: Lần sau
- **WHEN** quyền đã được cấp và ứng dụng mở lại hoặc cập nhật
- **THEN** không có hộp thoại quyền quản trị nào hiện ra

### Requirement: Mật khẩu của hub không bị lộ
Token và key SHALL được sinh ngẫu nhiên trên máy, ít nhất 32 byte, và chỉ tài khoản đó đọc được. Chúng MUST NOT hiện trên màn hình khi chưa được yêu cầu, và không nằm trong nhật ký hay dòng lệnh của tiến trình. Key trong link đăng nhập SHALL chỉ nằm sau dấu `#` và bị xoá khỏi thanh địa chỉ ngay khi trang mở.

#### Scenario: Tìm trong nhật ký và danh sách tiến trình
- **WHEN** đem các giá trị bí mật đi tìm trong nhật ký, tham số tiến trình và lịch sử của cửa sổ
- **THEN** không tìm thấy giá trị nào

#### Scenario: Cài mới
- **WHEN** hub được dựng lần đầu
- **THEN** NATS từ chối mọi kết nối không mã hoá

### Requirement: Một key dùng từ mọi máy
Hub SHALL có một key duy nhất cho mọi việc, kể cả cài, gỡ model và mời máy. Mọi thiết bị trong LAN hoặc Tailscale có key đó SHALL làm được như tại máy chủ. Hub MUST từ chối yêu cầu đến từ địa chỉ Internet công khai.

#### Scenario: Mở trang trên điện thoại
- **WHEN** người dùng quét mã QR ở thẻ "Mở từ máy khác"
- **THEN** trang mở ra đã đăng nhập, key không còn trên thanh địa chỉ, và lần sau mở lại không phải nhập gì

#### Scenario: Quản lý từ máy khác
- **WHEN** người dùng mở trang trên một máy khác và cài, chuyển, gỡ model hoặc mời máy
- **THEN** việc đó chạy đúng như khi làm tại máy chủ

#### Scenario: Không có key
- **WHEN** một yêu cầu không có key đúng tới bất kỳ đường nào ngoài trang, tài liệu, link file kết quả, `/health` và `/v1/hub`
- **THEN** hub trả 401 và không thay đổi gì

#### Scenario: Trang web lạ trong trình duyệt
- **WHEN** một trang web không phải của hub gọi vào hub từ trình duyệt đã đăng nhập
- **THEN** yêu cầu không mang key và bị từ chối

#### Scenario: Lỡ mở cổng ra Internet
- **WHEN** một yêu cầu đến từ địa chỉ công khai
- **THEN** hub trả 403 với lý do `not_local_network`, kể cả khi key đúng

#### Scenario: Phần mềm đang dùng key cũ
- **WHEN** phần mềm đã tích hợp từ trước gọi hub bằng key đang có
- **THEN** mọi thứ nó gọi được trước đây vẫn gọi được

### Requirement: Máy đã ghép giữ bản sao cấu hình
Mỗi máy tham gia SHALL tự giữ một bản sao đủ để dựng lại máy chủ, và cập nhật nó khi cấu hình đổi. Người dùng MUST NOT phải làm gì để có bản sao.

#### Scenario: Cấu hình đổi
- **WHEN** cấu hình của hub đổi trong lúc một máy tham gia đang nối
- **THEN** bản sao trên máy đó khớp cấu hình mới trong 30 giây

#### Scenario: Máy vừa bật lại
- **WHEN** một máy tham gia tắt lúc cấu hình đổi rồi bật lại
- **THEN** nó lấy bản sao mới ngay khi nối được hub

#### Scenario: Bản sao không hợp lệ
- **WHEN** bản sao nhận được thuộc hub khác, có cặp khoá không khớp, hoặc từ máy chủ có số lần thay thấp hơn
- **THEN** máy giữ nguyên bản đang có

### Requirement: Thay máy chủ
Người dùng SHALL biến được một máy đã ghép thành máy chủ của cùng hub, với cùng mã hub, key và token, mà không ghép lại máy nào. Hai máy chủ của cùng một hub thấy nhau thì chỉ một máy MUST tiếp tục, là máy được thay sau.

#### Scenario: Máy chủ hỏng hẳn
- **WHEN** máy chủ không còn trả lời và người dùng bấm "Biến máy này thành máy chủ" trên một máy đã ghép
- **THEN** các máy còn lại tự nối sang máy mới, và phần mềm dùng key cũ gọi được hub ở địa chỉ mới

#### Scenario: Máy chủ cũ còn sống
- **WHEN** người dùng thay máy chủ trong lúc máy cũ đang chạy
- **THEN** máy mới lấy cấu hình mới nhất, và máy cũ dừng vai trò máy chủ trước khi máy mới bắt đầu

#### Scenario: Máy chủ cũ im lặng
- **WHEN** nối được máy chủ cũ nhưng nó không xác nhận đã dừng
- **THEN** việc thay dừng lại, không đổi gì trên máy này, và màn hình bảo tắt máy cũ trước

#### Scenario: Máy chủ cũ bật lại sau đó
- **WHEN** máy chủ cũ khởi động và thấy một máy chủ có số lần thay cao hơn
- **THEN** nó tự thành máy tham gia, không phải ghép lại, và model trên máy đó dùng lại được

#### Scenario: Hai máy cùng được thay
- **WHEN** hai máy cùng được biến thành máy chủ trong lúc không thấy nhau
- **THEN** khi thấy nhau, mọi máy cùng theo một máy chủ và máy kia tự dừng

#### Scenario: Chưa có bản sao
- **WHEN** máy chủ không trả lời và máy này chưa từng nhận bản sao
- **THEN** ứng dụng nêu lý do và không tạo hay sửa file nào

#### Scenario: Nói trước thứ sẽ mất
- **WHEN** hộp xác nhận thay máy chủ hiện ra
- **THEN** nó nêu ngày giờ của bản sao, và nói rõ rằng việc đang chờ, kết quả chưa lấy và model trên máy chủ cũ không được mang theo

### Requirement: Hub trống vẫn dễ hiểu
Khi chưa có model và dịch vụ nào, giao diện SHALL chỉ ra việc nên làm tiếp. Dịch vụ chưa bao giờ được cài MUST hiện là "chưa cài", không phải là lỗi.

#### Scenario: Vừa cài xong
- **WHEN** người dùng mở giao diện lần đầu
- **THEN** mục "Cần chú ý" không báo lỗi nào về 9router, Muse, Flow hay D3

#### Scenario: Dịch vụ từng chạy nay hỏng
- **WHEN** 9router đã từng trả lời hub này rồi ngừng
- **THEN** giao diện báo đó là lỗi, không phải "chưa cài"

### Requirement: Chỉ cho người dùng cách gọi hub
Giao diện SHALL cho xem và chép địa chỉ gốc cùng key để dùng trong phần mềm khác, nêu riêng địa chỉ LAN và địa chỉ Tailscale nếu có. Key dạng chữ MUST được che cho tới khi người dùng bấm hiện; mã QR đăng nhập hiện sẵn như mẫu đã duyệt, vì người xem được trang đã đăng nhập.

#### Scenario: Lấy key để gọi API
- **WHEN** người dùng mở thẻ "Dùng từ phần mềm khác"
- **THEN** họ chép được địa chỉ và key, và một phần mềm dùng hai giá trị đó gọi được `GET /v1/models`
