# Spec Delta

## Purpose

Cho Windows và Mac vào chung một hub bằng ứng dụng, và luôn sẵn sàng nhận lệnh dù chưa có model.

## ADDED Requirements

### Requirement: Tham gia bằng mã
Trên máy chủ, "Mời máy" SHALL hiện một mã 8 số dùng một lần trong 10 phút. Gõ mã đó trong ứng dụng ở máy khác SHALL là đủ để tham gia. Windows và Mac MUST ghép được với nhau theo cả hai chiều.

#### Scenario: Mac vào hub Windows
- **WHEN** người dùng gõ mã của máy chủ Windows trong ứng dụng trên Mac
- **THEN** Mac có trong danh sách máy trong vòng 30 giây

#### Scenario: Không tự tìm thấy hub
- **WHEN** mạng chặn việc tự tìm tên `ai-hub.local`
- **THEN** ứng dụng cho gõ địa chỉ IP, và máy chủ hiện IP đó cạnh mã

#### Scenario: Mã sai hoặc hết hạn
- **WHEN** mã sai năm lần hoặc quá 10 phút
- **THEN** mã bị huỷ, và máy kia không nhận được thông tin bí mật nào

#### Scenario: Xem mã từ máy khác
- **WHEN** một máy khác trong LAN gọi đường dẫn tạo mã, kể cả với key quản trị
- **THEN** hub từ chối

### Requirement: Dòng lệnh mời vẫn dùng được
Dòng lệnh mời cho Windows SHALL chạy được khi máy chủ không có Git, và khi máy mới không có Python hay winget. Gói gửi đi MUST NOT chứa file bí mật, nhật ký, model hay môi trường Python.

#### Scenario: Có file riêng tư nằm lạc trong thư mục code
- **WHEN** trong thư mục `hub/` có file `ghi-chu.env` và `khoa.pem`
- **THEN** hai file đó không có trong gói

### Requirement: Máy chưa có model vẫn là một phần của hub
Mỗi máy đã ghép SHALL báo về hub tên máy, hệ điều hành, card đồ hoạ, bộ nhớ dùng được cho model và ổ đĩa, dù chưa có model nào.

#### Scenario: Máy Windows có card NVIDIA
- **WHEN** một máy Windows không có model tham gia hub
- **THEN** trong vòng 30 giây trang hiện tên card, tổng VRAM và ổ đĩa còn trống

#### Scenario: Mac chip Apple
- **WHEN** một Mac tham gia hub
- **THEN** trang hiện tên chip và phần bộ nhớ chung mà GPU dùng được, không phải toàn bộ RAM

#### Scenario: Máy không có GPU dùng được
- **WHEN** máy tham gia không có card NVIDIA và không phải Mac chip Apple
- **THEN** máy vẫn có trong danh sách, ghi rõ là không có GPU
