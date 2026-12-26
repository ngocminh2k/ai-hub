# Spec Delta

## Purpose

Máy tham gia hub từ bất kỳ bản cài nào của hub, và luôn sẵn sàng nhận lệnh dù chưa có model.

## ADDED Requirements

### Requirement: Mời được từ bản ZIP
Lệnh mời SHALL chạy trên máy chủ không có Git và thư mục hub không phải kho Git. Gói gửi đi MUST NOT chứa file bí mật, nhật ký, model hay môi trường Python.

#### Scenario: Máy chủ cài từ ZIP
- **WHEN** người dùng chạy `invite.ps1` trên máy chủ không có Git rồi dán dòng lệnh ở máy khác
- **THEN** máy kia tham gia được

#### Scenario: Có file riêng tư nằm lạc trong thư mục code
- **WHEN** trong `hub/` có file `ghi-chu.env` và `khoa.pem`
- **THEN** hai file đó không có trong gói

### Requirement: Máy chưa có model vẫn là một phần của hub
Mỗi máy đã ghép SHALL chạy worker, báo về hub tên máy, card đồ hoạ, VRAM và ổ đĩa, dù chưa có model nào.

#### Scenario: Máy mới tinh
- **WHEN** một máy không có model tham gia hub
- **THEN** trong vòng 30 giây máy đó có trong danh sách máy trên trang, với tổng VRAM và ổ đĩa còn trống

#### Scenario: Máy không có card NVIDIA
- **WHEN** máy tham gia không có card NVIDIA
- **THEN** máy vẫn có trong danh sách, ghi rõ là không có GPU

### Requirement: Máy mới không cần cài gì trước
Máy tham gia SHALL không cần có sẵn Python, winget hay quyền quản trị.

#### Scenario: Windows không có winget
- **WHEN** dòng lệnh mời chạy trên máy không có Python và không có winget
- **THEN** máy tham gia được
