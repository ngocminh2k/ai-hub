# Spec Delta

## Purpose

Cho Windows và Mac vào chung một hub bằng ứng dụng, trong LAN hay qua Tailscale, luôn sẵn sàng nhận lệnh dù chưa có model, và không bao giờ lẫn máy này với máy kia.

## ADDED Requirements

### Requirement: Tham gia bằng mã
"Mời máy", bấm từ máy nào cũng được, SHALL hiện một mã 8 số dùng một lần trong 10 phút. Mỗi lúc MUST chỉ có một lời mời. Gõ mã đó trong ứng dụng ở máy khác SHALL là đủ để tham gia. Windows và Mac MUST ghép được với nhau theo cả hai chiều.

#### Scenario: Mac vào hub Windows
- **WHEN** người dùng gõ mã của máy chủ Windows trong ứng dụng trên Mac
- **THEN** Mac có trong danh sách máy trong vòng 30 giây

#### Scenario: Không tự tìm thấy hub
- **WHEN** mạng chặn việc tự tìm tên `ai-hub.local`
- **THEN** ứng dụng cho gõ địa chỉ, và nơi hiện mã nêu cả địa chỉ LAN lẫn Tailscale

#### Scenario: Mã sai hoặc hết hạn
- **WHEN** mã sai năm lần hoặc quá 10 phút
- **THEN** mã bị huỷ, và máy kia không nhận được thông tin bí mật nào

#### Scenario: Bấm mời hai lần
- **WHEN** khay và trang cùng yêu cầu mã khi một mã còn hiệu lực
- **THEN** cả hai hiện cùng một mã và cùng giờ hết hạn

#### Scenario: Mời khi mạng chưa mở
- **WHEN** người dùng bấm mời trong lúc hub chỉ nghe trên chính máy chủ
- **THEN** không có mã nào được tạo, và màn hình chỉ cách cấp quyền mạng trước

#### Scenario: Huỷ lời mời
- **WHEN** người dùng bấm huỷ
- **THEN** mã hết hiệu lực và cổng 8132 đóng

#### Scenario: Máy đang thuộc hub khác
- **WHEN** máy đã ghép với một hub và người dùng gõ mã của hub khác
- **THEN** ứng dụng hỏi trước khi chuyển, và từ chối thì thông tin hub cũ còn nguyên

#### Scenario: Lấy mã từ điện thoại
- **WHEN** người dùng bấm "Mời máy" trên trang đang mở ở điện thoại
- **THEN** mã hiện ngay ở đó và dùng được như mã lấy tại máy chủ

### Requirement: Dòng lệnh mời vẫn dùng được
Dòng lệnh mời cho Windows SHALL chạy được khi máy chủ không có Git, và khi máy mới không có Python hay winget. Gói gửi đi MUST NOT chứa file bí mật, nhật ký, model hay môi trường Python.

#### Scenario: Có file riêng tư nằm lạc trong thư mục code
- **WHEN** trong thư mục `hub/` có file `ghi-chu.env` và `khoa.pem`
- **THEN** hai file đó không có trong gói

#### Scenario: Code riêng của người dùng
- **WHEN** người dùng tự thêm `adapters/rieng.py` vào bản đã cài
- **THEN** file đó không có trong gói

### Requirement: Máy chưa có model vẫn là một phần của hub
Mỗi máy đã ghép SHALL báo về hub tên máy, hệ điều hành, card đồ hoạ, bộ nhớ dùng được cho model và ổ đĩa, dù chưa có model nào. Mỗi máy MUST có một mã riêng không đổi khi đổi tên hay cập nhật; danh sách máy đọc được qua `GET /v1/machines`.

#### Scenario: Máy Windows có card NVIDIA
- **WHEN** một máy Windows không có model tham gia hub
- **THEN** trong vòng 30 giây trang hiện tên card, tổng VRAM và ổ đĩa còn trống

#### Scenario: Mac chip Apple
- **WHEN** một Mac tham gia hub
- **THEN** trang hiện tên chip và phần bộ nhớ chung mà GPU dùng được, không phải toàn bộ RAM

#### Scenario: Máy không có GPU dùng được
- **WHEN** máy tham gia không có card NVIDIA và không phải Mac chip Apple
- **THEN** máy vẫn có trong danh sách, ghi rõ là không có GPU

#### Scenario: Hai máy trùng tên
- **WHEN** hai máy cùng tên `MÁY VĂN PHÒNG` tham gia hub
- **THEN** danh sách có đủ hai máy, và trạng thái của máy này không ghi đè máy kia

#### Scenario: Máy dùng phiên bản cũ
- **WHEN** một máy chạy worker bản cũ, không gửi thông tin máy
- **THEN** model của nó vẫn được phục vụ như trước

### Requirement: Dùng được qua Tailscale
Khi máy chủ và máy kia cùng tailnet, ghép máy, mở trang, gọi API và chạy model SHALL dùng được như trong LAN, không phải cấu hình gì thêm. Máy đã ghép MUST tự đổi giữa LAN và Tailscale mà không phải ghép lại. Hub không có Tailscale MUST chạy bình thường.

#### Scenario: Ghép từ một nơi khác
- **WHEN** máy mới ở mạng khác nhưng cùng tailnet mở màn hình tham gia
- **THEN** hub hiện trong danh sách kèm tên, và gõ mã 8 số là vào được

#### Scenario: Mang laptop ra khỏi nhà
- **WHEN** một máy đang nối qua LAN chuyển sang mạng khác và Tailscale đang bật ở cả hai đầu
- **THEN** trong vòng 60 giây sau khi có mạng, máy online trở lại với cùng mã, cùng model, và trang ghi là nối qua Tailscale

#### Scenario: Địa chỉ cũ nay thuộc máy khác
- **WHEN** địa chỉ đã nhớ của hub được cấp cho một thiết bị khác
- **THEN** máy không gửi token tới đó, và thử địa chỉ tiếp theo

#### Scenario: Gọi bằng tên Tailscale
- **WHEN** phần mềm gọi hub bằng tên MagicDNS và nhận link ảnh hoặc video
- **THEN** link dùng đúng tên đó và mở được từ máy đang gọi

### Requirement: Không nhầm máy và không nhầm hub
Mọi việc giao cho một máy SHALL đi theo mã của máy, không theo tên hay địa chỉ. Hub MUST phát hiện hai máy dùng chung một mã. Máy MUST NOT xoá hay dùng model của hub khác. Người dùng SHALL luôn thấy được đang quản lý hub nào và máy nào đã trả lời.

#### Scenario: Chép cả thư mục cấu hình sang máy khác
- **WHEN** hai máy cùng chạy với một mã máy
- **THEN** trong vòng 60 giây trang báo hai máy trùng mã, hub không cài gì thêm vào mã đó, và bấm "Đây là máy khác" trên một máy thì cả hai trở lại bình thường

#### Scenario: Khởi động lại nhiều lần
- **WHEN** một máy khởi động lại năm lần liên tiếp
- **THEN** nó không bị báo là trùng mã

#### Scenario: Hai hub cùng mạng
- **WHEN** ứng dụng tìm thấy hai hub
- **THEN** cả hai hiện với tên khác nhau để chọn, và máy đã ghép với hub này không bao giờ nối sang hub kia

#### Scenario: Chuyển sang hub khác
- **WHEN** một máy đang giữ model `qwen` của hub A được ghép sang hub B, và hub B cũng có model tên `qwen` ở máy khác
- **THEN** file của hub A còn nguyên trên đĩa, và máy không báo với hub B là có model đó

#### Scenario: Biết máy nào trả lời
- **WHEN** một yêu cầu chat hoặc một job chạy xong
- **THEN** câu trả lời nêu mã của máy đã chạy, trùng với một máy trong `GET /v1/machines`

### Requirement: Chỉnh máy từ xa
Người dùng SHALL đổi được tên máy và bật tắt việc nhận lệnh cài của bất kỳ máy nào đang online, từ trang quản lý. Thay đổi MUST được lưu trên chính máy đó.

#### Scenario: Đổi tên máy
- **WHEN** người dùng đổi tên một máy từ trang trên máy khác
- **THEN** tên mới hiện ở mọi nơi, và model, việc đang chờ của máy đó không đổi

#### Scenario: Máy đang tắt
- **WHEN** người dùng đổi thiết lập của một máy đang offline
- **THEN** hub trả 503 nêu tên máy và không ghi gì
