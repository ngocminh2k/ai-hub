# Spec Delta

## Purpose

Cho người dùng một ứng dụng bình thường: tải một file, mở lên, thấy giao diện, và biết hub đang sống hay không chỉ bằng một cái nhìn vào khay hệ thống.

## ADDED Requirements

### Requirement: Một file cài cho mỗi hệ máy
Mỗi bản phát hành SHALL có một file cài cho Windows 10 và 11 64-bit và một file cho Mac chip Apple. Cài xong, hub MUST chạy được mà không cần Python, Git, Docker, Node hay Internet.

#### Scenario: Windows sạch
- **WHEN** người dùng mở file `.exe` trên máy sạch rồi chọn "Máy chủ"
- **THEN** giao diện hiện ra trong cửa sổ, đã đăng nhập, và máy đó có trong danh sách máy

#### Scenario: Mac sạch
- **WHEN** người dùng kéo ứng dụng từ `.dmg` vào Applications, mở lên và chọn "Máy chủ"
- **THEN** kết quả giống như trên Windows

#### Scenario: Không có mạng Internet
- **WHEN** máy không có Internet trong lúc cài và mở lần đầu
- **THEN** hub vẫn chạy và mở được giao diện

#### Scenario: Tên người dùng có dấu
- **WHEN** tài khoản Windows hoặc thư mục cài có dấu tiếng Việt và khoảng trắng
- **THEN** cài và chạy giống như bình thường

#### Scenario: Người tải cả repo
- **WHEN** người dùng tải ZIP của repo và chạy `setup.bat` hoặc `setup.command`
- **THEN** bản cài ghi trong `release.json` của chính repo đó được tải, kiểm mã băm rồi mở; sai mã băm thì dừng và không chạy gì

#### Scenario: Gói cài không bị sửa khi chạy
- **WHEN** ứng dụng đã chạy, ghép máy và được khởi động lại
- **THEN** không file nào trong thư mục cài thay đổi, và trên Mac chữ ký của ứng dụng vẫn hợp lệ

#### Scenario: Biến môi trường lạ của người dùng
- **WHEN** máy có sẵn `PYTHONPATH`, `PYTHONHOME` hoặc `AI_HUB_URL` trỏ đi nơi khác
- **THEN** hub của ứng dụng chạy đúng như trên máy không có các biến đó

### Requirement: Chọn vai trò ở lần đầu
Lần mở đầu tiên SHALL hỏi máy này là máy chủ hay tham gia hub có sẵn, và nơi để model. Các lần sau MUST NOT hỏi lại. Màn hình "Máy này" SHALL có trên mọi máy để đổi thư mục model, việc nhận lệnh cài và tự chạy cùng máy.

#### Scenario: Đã có hub trong mạng
- **WHEN** ứng dụng mở lần đầu trong mạng đã có hub
- **THEN** màn hình cho biết đã thấy hub nào và gợi ý tham gia

#### Scenario: Đóng giữa chừng
- **WHEN** người dùng đóng ứng dụng khi chưa chọn xong vai trò
- **THEN** không có cấu hình dở dang nào, và lần mở sau hỏi lại từ đầu

### Requirement: Khay hệ thống cho biết tình trạng
Biểu tượng SHALL luôn có khi ứng dụng chạy, và phân biệt được ba tình trạng: chạy tốt, cần chú ý, đã dừng, không chỉ bằng màu. Bấm vào SHALL mở giao diện.

#### Scenario: Một phần của hub hỏng
- **WHEN** một tiến trình của hub không mở lại được
- **THEN** trong vòng 15 giây biểu tượng đổi sang "cần chú ý" và thực đơn nêu phần nào hỏng

#### Scenario: Thực đơn trên máy chủ
- **WHEN** người dùng mở thực đơn của biểu tượng
- **THEN** có trạng thái, Mở AI Hub, Mời máy, Máy này, Khởi động lại, Chạy cùng máy tính, Mở thư mục nhật ký, và Thoát

#### Scenario: Thực đơn trên máy tham gia
- **WHEN** người dùng mở thực đơn trên máy tham gia
- **THEN** không có "Mời máy", và "Mở AI Hub" mở trang của hub trong trình duyệt, đã đăng nhập

### Requirement: Giao diện trong cửa sổ riêng
Ứng dụng SHALL mở giao diện quản lý trong cửa sổ của nó mà không bắt gõ key. Trình duyệt trên máy khác MUST thấy cùng giao diện và làm được cùng các việc sau khi mở link đăng nhập một lần. Ứng dụng MUST chỉ mở trang khi router do chính nó mở đã sẵn sàng.

#### Scenario: Đóng cửa sổ
- **WHEN** người dùng đóng cửa sổ
- **THEN** hub vẫn phục vụ, và lần đầu tiên có thông báo rằng ứng dụng còn ở khay hệ thống

#### Scenario: Mở ứng dụng lần thứ hai
- **WHEN** người dùng mở ứng dụng khi nó đang chạy
- **THEN** cửa sổ đang có hiện lên, và không có hub thứ hai nào được chạy

#### Scenario: Link ra ngoài
- **WHEN** người dùng bấm một link ngoài hub trong cửa sổ
- **THEN** link mở trong trình duyệt, và trang ngoài đó không có quyền gì với ứng dụng

#### Scenario: Chương trình khác chiếm cổng của router
- **WHEN** router chết và một chương trình khác giữ cổng 8131
- **THEN** cửa sổ không mở trang của chương trình đó, không gửi key cho nó, và khay nêu cổng bị chiếm

#### Scenario: Còn key cũ trong cửa sổ
- **WHEN** cửa sổ từng lưu một key khác
- **THEN** ứng dụng vẫn đăng nhập bằng key hiện tại

### Requirement: Giữ hub luôn chạy
Tiến trình của hub thoát bất ngờ SHALL được mở lại. Khi ứng dụng thoát hoặc sập, MUST NOT còn tiến trình nào của hub, kể cả tiến trình chạy model.

#### Scenario: Router chết
- **WHEN** tiến trình router bị giết một lần khi các phần khác đang tốt
- **THEN** hub trả lời lại trong vòng 10 giây

#### Scenario: Ứng dụng bị giết
- **WHEN** ứng dụng bị giết từ trình quản lý tác vụ, hoặc bằng `kill -9` trên Mac, trong lúc một model đang nạp
- **THEN** trong vòng 5 giây các cổng và bộ nhớ GPU của hub được trả lại, và mở lại ứng dụng thì chạy bình thường

#### Scenario: Một phần cứ hỏng mãi
- **WHEN** một tiến trình thoát ngay sau mỗi lần được mở
- **THEN** khoảng cách giữa hai lần thử tăng dần tới 60 giây, và nhật ký không lớn quá mức xoay

#### Scenario: Khởi động lại máy
- **WHEN** "Chạy cùng máy tính" đang bật và người dùng đăng nhập lại
- **THEN** trong vòng 60 giây hub phục vụ được, ứng dụng nằm ở khay và không tự mở cửa sổ

#### Scenario: Thoát khi đang có việc
- **WHEN** người dùng chọn Thoát trong lúc máy đang chạy một việc
- **THEN** ứng dụng hỏi lại và nêu việc đang chạy; đồng ý thì việc được chờ thêm tối đa 10 giây rồi hub dừng

### Requirement: Nhẹ khi không dùng
Khi cửa sổ đã đóng và không có việc, phần vỏ SHALL dùng dưới 60 MB bộ nhớ và dưới 1% một nhân CPU. Đo bằng tay trên máy thật; đây là mục tiêu, không chặn phát hành.

#### Scenario: Để yên một giờ
- **WHEN** ứng dụng nằm ở khay một giờ không có việc
- **THEN** số đo của tiến trình ứng dụng nằm dưới hai mức trên

### Requirement: Gỡ được
Gỡ ứng dụng SHALL dừng hub, bỏ tự chạy và bỏ luật tường lửa; Windows được hỏi quyền quản trị thêm một lần cho việc này. Model, token và key MUST được giữ, và người dùng được cho biết chúng nằm ở đâu.

#### Scenario: Gỡ rồi cài lại
- **WHEN** người dùng gỡ rồi cài lại ứng dụng
- **THEN** các máy đã ghép nối lại được mà không cần mời lại

### Requirement: Biết khi có bản mới
Ứng dụng SHALL cho biết có bản mới và mở trang tải khi người dùng bấm. Nó MUST NOT tự tải hay tự cài, và không gửi thông tin nào về máy hay người dùng.

#### Scenario: Có bản mới
- **WHEN** repo ghi một phiên bản cao hơn bản đang chạy
- **THEN** trong vòng 24 giờ thực đơn khay có mục "Có bản mới"

#### Scenario: Không có Internet
- **WHEN** không đọc được thông tin bản mới
- **THEN** ứng dụng không báo lỗi và hub chạy bình thường
