# Spec Delta

## Purpose

Cho phần mềm gọi model ngôn ngữ chạy trong LAN bằng đúng cách nó đang gọi model trên mạng, chỉ đổi tên model.

## ADDED Requirements

### Requirement: Gọi như OpenAI
Model ngôn ngữ đã cài SHALL trả lời `POST /v1/chat/completions`, có và không có trả từng phần. Model embedding SHALL trả lời `POST /v1/embeddings`.

#### Scenario: Trả từng phần
- **WHEN** phần mềm gọi với `stream: true`
- **THEN** các đoạn chữ tới dần theo dạng SSE và kết thúc bằng `data: [DONE]`

#### Scenario: Thư viện OpenAI
- **WHEN** thư viện `openai` của Python gọi hub với tên model trong LAN
- **THEN** nó chạy được mà không cần đổi gì ngoài địa chỉ, key và tên model

#### Scenario: Độ trễ do hub thêm vào
- **WHEN** model đã nạp sẵn trên một máy khác trong LAN
- **THEN** đoạn chữ đầu tiên tới chậm hơn gọi thẳng không quá 100 ms (trung vị của 20 lần)

### Requirement: Không ảnh hưởng model đang có
Tên model của hub SHALL được tìm trước. Mọi tên khác MUST đi đúng đường như trước đây, và tên trùng với model đang có MUST bị từ chối lúc cài.

#### Scenario: Model của 9router
- **WHEN** phần mềm gọi một model không phải của hub
- **THEN** yêu cầu tới 9router như trước

#### Scenario: Đặt tên trùng
- **WHEN** người dùng đặt tên model mới là `flow-image`
- **THEN** hub từ chối với 422

### Requirement: Dùng chung card đồ hoạ an toàn
Yêu cầu chat SHALL theo cùng luật VRAM với việc trong hàng đợi. Nạp model để chat MUST NOT làm hỏng việc đang chạy trên máy đó.

#### Scenario: Card đang giữ một model rảnh
- **WHEN** có yêu cầu chat và card chỉ đủ chỗ nếu nhả một model đang rảnh
- **THEN** model rảnh được nhả, model chat được nạp và trả lời

#### Scenario: Card đang bận thật
- **WHEN** không đủ chỗ vì một việc khác đang chạy
- **THEN** yêu cầu chờ tới hết hạn chờ rồi trả 503 kèm `Retry-After`, và việc đang chạy không bị ảnh hưởng

### Requirement: Dừng khi khách bỏ đi
Khi phần mềm ngắt kết nối, model SHALL ngừng sinh chữ trong vòng 5 giây.

#### Scenario: Ngắt giữa câu trả lời dài
- **WHEN** phần mềm đóng kết nối khi model đang trả lời
- **THEN** trong vòng 5 giây model nhận được yêu cầu tiếp theo

### Requirement: Máy chạy model không mở thêm cổng
Máy chạy model MUST NOT mở cổng nào ra mạng LAN. Mọi yêu cầu đi qua hub và cần key.

#### Scenario: Quét cổng từ máy khác
- **WHEN** một máy trong LAN thử nối vào cổng của tiến trình chạy model
- **THEN** không nối được
