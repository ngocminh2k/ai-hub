# Spec Delta

## Purpose

Đặt mỗi model lên một máy chịu được nó và giữ nó ở đó, để người dùng luôn biết model nào đang ở đâu.

## ADDED Requirements

### Requirement: Nói rõ từng máy đủ hay thiếu gì
Với một model cụ thể, hub SHALL liệt kê mọi máy đã biết kèm kết luận đủ điều kiện hay không. Máy không đủ MUST có lý do kèm con số.

#### Scenario: Thiếu VRAM
- **WHEN** model cần 9.200 MB và một máy có card 8 GB
- **THEN** máy đó hiện là không đủ, kèm số cần và số có

#### Scenario: Thiếu ổ đĩa
- **WHEN** cài model sẽ để lại dưới 10 GB trống trên ổ chứa model
- **THEN** máy đó hiện là không đủ, kèm số còn thiếu

#### Scenario: Sai loại GPU
- **WHEN** model chỉ chạy được trên card NVIDIA và máy là Mac
- **THEN** máy đó hiện là không đủ, kèm lý do

#### Scenario: Máy đang bận
- **WHEN** một máy đủ tổng VRAM nhưng lúc này đang chạy việc khác
- **THEN** máy đó vẫn đủ điều kiện

#### Scenario: Máy dùng worker cũ
- **WHEN** một máy chạy worker bản cũ
- **THEN** máy đó hiện là không đủ, kèm lời nhắc cập nhật ứng dụng

### Requirement: Tự chọn máy
Khi người dùng không chỉ định, hub SHALL chọn trong các máy đủ điều kiện máy có phần VRAM đã dành cho model khác thấp nhất. Cùng một tình trạng MUST luôn cho cùng một lựa chọn, và trang nói vì sao chọn máy đó.

#### Scenario: Hai máy đủ điều kiện
- **WHEN** hai máy cùng card, một máy đã giữ hai model và một máy chưa giữ model nào
- **THEN** máy chưa giữ model nào được chọn

#### Scenario: Có máy GPU và máy CPU
- **WHEN** một máy có GPU và một máy không GPU cùng đủ điều kiện
- **THEN** máy có GPU được chọn, dù đang giữ nhiều model hơn

#### Scenario: Hai lệnh cài cùng lúc
- **WHEN** hai model được yêu cầu cài cùng lúc, không chỉ định máy
- **THEN** lần chọn sau đã tính cả model của lần trước

#### Scenario: Không máy nào đủ
- **WHEN** không máy nào đủ điều kiện
- **THEN** hub trả 409 kèm lý do của từng máy, không ghi lệnh nào và không máy nào tải gì

### Requirement: Người dùng chỉ định được máy
Người dùng SHALL chọn được một máy cụ thể trong các máy đủ điều kiện. Chỉ định máy không đủ MUST bị từ chối.

#### Scenario: Chỉ định máy thiếu VRAM
- **WHEN** yêu cầu cài nêu tên một máy không đủ VRAM
- **THEN** hub trả 409 kèm số cần và số có

### Requirement: Model khoá vào máy
Model đã gán cho một máy SHALL chỉ chạy trên máy đó cho tới khi người dùng đổi. Hub MUST NOT tự chuyển hay tự tải model sang máy khác.

#### Scenario: Máy giữ model bị tắt
- **WHEN** máy giữ model tắt
- **THEN** model hiện offline kèm tên máy, yêu cầu gọi nó trả 503 nêu tên máy, và không máy nào khác tải model

#### Scenario: Máy bật lại
- **WHEN** máy đó bật lại
- **THEN** model tự có lại trong vòng 60 giây mà không tải lại

#### Scenario: Máy khác có sẵn file của model
- **WHEN** một máy còn file của model nhưng không được gán
- **THEN** máy đó không nhận yêu cầu của model

#### Scenario: Máy chủ khởi động lại
- **WHEN** máy chủ hub khởi động lại
- **THEN** mọi model vẫn thuộc đúng máy như trước, và model ở máy đang tắt vẫn hiện offline kèm tên máy

### Requirement: Lệnh đúng hub, đúng máy, đúng lần cài
Mỗi máy SHALL chỉ làm theo lệnh của hub nó đã ghép, gửi cho đúng mã máy của nó, và không cũ hơn lệnh đã nhận. Máy MUST NOT xoá file model vì kho lệnh mất hay không đọc được, và MUST NOT xoá model của hub khác hay máy khác.

#### Scenario: Lệnh của hub khác
- **WHEN** trong kho có một lệnh mang mã của hub khác
- **THEN** không máy nào tải hay xoá gì theo lệnh đó

#### Scenario: Lệnh cũ tới sau
- **WHEN** một lệnh cũ được ghi lại sau khi máy đã nhận lệnh mới hơn
- **THEN** máy bỏ qua lệnh cũ, và hub ghi lại lệnh đúng

#### Scenario: Hai máy trùng tên
- **WHEN** hai máy cùng tên và model được cài vào một trong hai
- **THEN** chỉ đúng máy có mã được chọn tải và phục vụ model

#### Scenario: Hai máy chung một ổ chứa model
- **WHEN** hai máy cùng trỏ thư mục model vào một ổ mạng, và model được chuyển từ máy này sang máy kia
- **THEN** máy cũ chỉ xoá thư mục của chính nó, và model ở máy mới còn nguyên

#### Scenario: Kho lệnh bị mất
- **WHEN** kho lệnh trên máy chủ bị xoá hoặc hỏng
- **THEN** không máy nào xoá file, model vẫn phục vụ, và danh sách model có lại trong vòng 2 phút

#### Scenario: Mất kho sau khi gỡ
- **WHEN** model bị gỡ lúc máy giữ nó đang tắt, rồi kho lệnh mất, rồi máy đó bật lại
- **THEN** model không sống lại, và máy xoá file của nó

### Requirement: Chủ máy từ chối được
Mỗi máy SHALL có thiết lập để không nhận lệnh cài từ hub, và để chọn thư mục chứa model.

#### Scenario: Máy không nhận lệnh cài
- **WHEN** thiết lập đó đang bật
- **THEN** máy không được chọn, hiện lý do trên trang, và các model đang có vẫn chạy

### Requirement: Quản lý từ máy nào cũng được mà không đè nhau
Cài, gỡ, chuyển máy và thử lại SHALL làm được từ mọi thiết bị có key của hub. Lệnh thay đổi một model đang có MUST nêu phiên bản người gọi đang nhìn thấy, và MUST bị từ chối khi model đã đổi từ lúc đó. Trang SHALL nêu tên model, tên máy và dung lượng trước khi gỡ hoặc chuyển.

#### Scenario: Trang cũ trên một máy khác
- **WHEN** máy X vừa chuyển model sang PC-B, và trang chưa tải lại trên máy Y bấm gỡ model đó
- **THEN** hub trả 409 `changed`, không gỡ gì, và trang trên máy Y hiện tình trạng mới

#### Scenario: Xoá rồi cài lại trong lúc trang kia còn mở
- **WHEN** model bị gỡ và cài lại cùng tên, rồi một trang cũ gửi lệnh gỡ lần nữa
- **THEN** bản mới không bị gỡ

#### Scenario: Không có key
- **WHEN** một yêu cầu cài không có key đúng
- **THEN** hub trả 401 và không máy nào tải gì
