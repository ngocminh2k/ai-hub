# Spec Delta

## Purpose

Bỏ những khoảng chờ do chính hub tạo ra, để thời gian người dùng đợi là thời gian của model.

Số đo trước khi sửa, ngày 2026-12-26, trên máy chủ thật: danh sách model 943 ms; hỏi kết quả job 10 ms, và 61 ms khi 10 yêu cầu cùng lúc; worker nhìn hàng đợi mỗi giây một lần; chờ cố ý 1 tới 4 giây trước khi nạp model.

Các mức thời gian qua LAN được đo tay trên hai máy thật và ghi lại; test tự động chỉ kiểm hành vi và đo trên một máy.

## ADDED Requirements

### Requirement: Việc được nhận ngay
Khi model đã nạp và đang rảnh, việc mới SHALL được máy bắt đầu làm trong dưới 50 ms kể từ lúc hub nhận (trung vị của 50 lần).

#### Scenario: Model đã nạp sẵn
- **WHEN** một việc được gửi tới model đang rảnh trên máy khác trong LAN
- **THEN** máy đó bắt đầu làm trong dưới 50 ms

#### Scenario: Tín hiệu báo việc bị mất
- **WHEN** tín hiệu báo có việc không tới được máy
- **THEN** việc vẫn được nhận trong vòng 2 giây

### Requirement: Không chờ nhường khi không có ai để nhường
Khi chỉ một máy giữ model, máy đó SHALL nạp ngay khi đủ chỗ. Khi nhiều máy cùng giữ model, máy đã nạp sẵn và máy rảnh hơn MUST vẫn được ưu tiên như hiện nay.

#### Scenario: Model khoá ở một máy
- **WHEN** có việc cho một model chưa nạp, chỉ có ở một máy còn đủ chỗ
- **THEN** máy bắt đầu nạp trong dưới 200 ms

#### Scenario: Hai máy cùng giữ model
- **WHEN** một máy đã nạp sẵn và một máy chưa nạp
- **THEN** máy đã nạp sẵn nhận việc

### Requirement: Đọc trạng thái nhanh
Danh sách model và kết quả job SHALL trả lời nhanh khi hub đang chạy bình thường: danh sách model dưới 50 ms khi vừa được hỏi trong 5 giây trước, kết quả job dưới 5 ms khi hỏi lẻ và dưới 20 ms khi 10 yêu cầu cùng lúc (trung vị).

#### Scenario: Hỏi danh sách model liên tục
- **WHEN** danh sách model được hỏi lần thứ hai trong 5 giây
- **THEN** câu trả lời tới trong dưới 50 ms

#### Scenario: Vừa cài hoặc gỡ model
- **WHEN** trạng thái một model của hub thay đổi
- **THEN** lần hỏi tiếp theo thấy trạng thái mới, không phải bản đã nhớ

#### Scenario: Một nguồn bị treo
- **WHEN** 9router không trả lời
- **THEN** danh sách vẫn có model của các nguồn khác, và lần hỏi sau không phải chờ 9router lại từ đầu

#### Scenario: NATS khởi động lại
- **WHEN** NATS dừng rồi chạy lại
- **THEN** router tự nối lại, và trong lúc đứt nó trả 503 trong vòng 6 giây chứ không treo

#### Scenario: Hàng đợi của máy chết giữa việc
- **WHEN** máy chết khi đang chạy một việc của model cài qua hub, rồi bật lại
- **THEN** việc được chạy lại trong vòng 2 phút sau khi máy sẵn sàng, không phải sau một giờ
