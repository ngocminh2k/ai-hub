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

### Requirement: Tự chọn máy
Khi người dùng không chỉ định, hub SHALL chọn trong các máy đủ điều kiện máy có phần VRAM đã dành cho model khác thấp nhất. Cùng một tình trạng MUST luôn cho cùng một lựa chọn, và trang nói vì sao chọn máy đó.

#### Scenario: Hai máy đủ điều kiện
- **WHEN** hai máy cùng card, một máy đã giữ hai model và một máy chưa giữ model nào
- **THEN** máy chưa giữ model nào được chọn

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
- **THEN** mọi model vẫn thuộc đúng máy như trước

### Requirement: Chủ máy từ chối được
Mỗi máy SHALL có thiết lập để không nhận lệnh cài từ hub, và để chọn thư mục chứa model.

#### Scenario: Máy không nhận lệnh cài
- **WHEN** thiết lập đó đang bật
- **THEN** máy không được chọn, hiện lý do trên trang, và các model đang có vẫn chạy

### Requirement: Chỉ quản trị viên đổi được
Cài, gỡ, chuyển máy và thử lại MUST cần key quản trị.

#### Scenario: Phần mềm dùng key thường
- **WHEN** một phần mềm gọi lệnh cài bằng key gọi AI
- **THEN** hub trả 403 và không máy nào tải gì
