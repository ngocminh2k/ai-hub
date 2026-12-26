# Spec Delta

## Purpose

Nhiều chương trình cùng dùng một card mà không giẫm lên nhau: ai cũng tới lượt, ai cũng biết mình còn chờ bao lâu, và card không bao giờ nhận việc mới khi việc cũ thật ra vẫn đang chạy.

## ADDED Requirements

### Requirement: Một hàng cho mọi lời gọi qua hub
Mọi lời gọi tới một model qua hub SHALL đi qua cùng một hàng của model đó, dù gọi bằng job, chat, embedding hay gọi thẳng. Hub MUST NOT cho lời gọi thẳng chen trước việc đang chờ. Lời hỏi sức khoẻ không vào hàng.

#### Scenario: Gọi thẳng khi đang có việc chờ
- **WHEN** D3 đang bận, một job của chương trình A đang chờ, rồi chương trình B gọi `/v1/systemone`
- **THEN** job của A chạy trước, lời gọi của B chạy sau

#### Scenario: Hỏi sức khoẻ khi model bận
- **WHEN** D3 đang chạy một việc dài và có người hỏi sức khoẻ
- **THEN** câu trả lời về ngay, không chờ việc đó

### Requirement: Chia lượt giữa các chương trình
Khi nhiều chương trình cùng chờ một model, hub SHALL cho lần lượt mỗi chương trình một việc. Trong một chương trình, việc gửi trước chạy trước. Chương trình được nhận ra bằng header `X-AI-Client`; không có thì bằng địa chỉ máy gọi.

#### Scenario: Một chương trình gửi rất nhiều việc
- **WHEN** A đã gửi 10 việc, việc đầu đang chạy, rồi B gửi 1 việc
- **THEN** B chờ tối đa thêm một việc của A sau việc đang chạy

#### Scenario: Người mới tới liên tục
- **WHEN** A còn việc chờ và mỗi phút lại có một chương trình mới gửi việc
- **THEN** A vẫn tới lượt, không bị đẩy lùi mãi

#### Scenario: Hàng của một chương trình đầy
- **WHEN** A đã có 10 việc chờ và gửi thêm
- **THEN** A nhận 429 kèm `Retry-After`; B vẫn gửi được

### Requirement: Biết còn chờ bao lâu
Trả lời khi tạo job và khi hỏi job SHALL có `state` (`waiting` hoặc `running`), số việc đứng trước `ahead`, và ước tính `wait_seconds`. Chưa có số đo thì `wait_seconds` MUST là `null`, không đoán. Trường `status` cũ giữ nguyên nghĩa.

#### Scenario: Việc thứ ba trong hàng
- **WHEN** một việc đang chạy, một việc đang chờ và khách tạo việc nữa
- **THEN** trả lời có `status: "queued"`, `state: "waiting"`, `ahead: 2`

#### Scenario: Model chưa chạy lần nào
- **WHEN** hub chưa đo được lần chạy nào của model
- **THEN** `wait_seconds` là `null`

### Requirement: Huỷ và hạn chờ
Người gửi SHALL huỷ được việc chưa chạy và đặt được hạn "không bắt đầu trước N giây thì bỏ". Việc đã huỷ hoặc quá hạn MUST NOT chạy.

#### Scenario: Huỷ việc đang chờ
- **WHEN** khách gọi `DELETE /v1/jobs/{id}` cho việc đang chờ
- **THEN** việc thành `failed` với `reason: "cancelled"` và không bao giờ chạy

#### Scenario: Huỷ việc đang chạy
- **WHEN** việc đã bắt đầu
- **THEN** 409 `already_running`, việc chạy tiếp

#### Scenario: Quá hạn chờ
- **WHEN** việc có `deadline_seconds: 60` mà sau 60 giây chưa tới lượt
- **THEN** việc thành `failed` với `reason: "expired"`

#### Scenario: Người gọi thẳng đã bỏ đi
- **WHEN** lời gọi thẳng hết thời gian chờ của người gọi mà chưa tới lượt
- **THEN** lời gọi đó bị bỏ khỏi hàng, card không chạy việc không còn ai nhận

### Requirement: Card chỉ nhận việc mới khi thật sự rảnh
Khi model không trả lời kịp, hub SHALL báo lỗi cho người gọi đúng hạn nhưng giữ chỗ cho tới khi model trả lời xong, ngắt kết nối, hoặc quá một giờ. Hub MUST NOT gửi việc mới trong lúc đó.

#### Scenario: D3 chạy quá 10 phút
- **WHEN** một việc D3 vượt 600 giây và việc sau đang chờ
- **THEN** người gọi nhận lỗi hết giờ ở giây 600, việc sau chỉ bắt đầu khi D3 đã xong việc cũ

### Requirement: Model cần cả card
Model khai là cần cả card SHALL được nạp sau khi các model rảnh trên card đó đã gỡ khỏi bộ nhớ và việc đang chạy đã xong. Trong lúc nó chờ nạp, model khác trên card đó MUST NOT bắt đầu việc mới. Model đã nạp sẵn thì chạy ngay.

#### Scenario: D3 cần nạp khi model nhạc đang chạy
- **WHEN** model nhạc đang làm một việc, còn 5 việc chờ, và D3 chưa nạp có việc mới
- **THEN** model nhạc làm xong việc đang chạy rồi nhường; D3 nạp và chạy; 5 việc kia không bị mất

### Requirement: Máy chết thì việc được làm lại
Việc đang chạy trên máy mất liên lạc SHALL quay lại hàng trong khoảng 2 phút, giữ chỗ cũ. Một việc MUST NOT được bắt đầu quá 3 lần. Kết quả đã có MUST NOT bị ghi đè.

#### Scenario: Tắt máy giữa chừng
- **WHEN** máy đang chạy việc bị tắt và một máy khác cũng có model đó
- **THEN** máy kia bắt đầu lại việc trong khoảng 2 phút

#### Scenario: Việc làm sập máy
- **WHEN** một việc đã bắt đầu 3 lần mà lần nào máy cũng mất liên lạc
- **THEN** việc thành `failed` với `reason: "machine_lost"`, các việc sau chạy tiếp

### Requirement: Không tự cắt nội dung
Hub MUST NOT rút ngắn hay sửa nội dung người gửi để việc chạy nhanh hơn.

#### Scenario: Văn bản rất dài
- **WHEN** khách gửi văn bản dài trong giới hạn kích thước
- **THEN** model nhận đủ văn bản đó

### Requirement: Máy bản cũ vẫn chạy
Khi còn máy bản cũ phục vụ một model, hub SHALL dùng hàng cũ cho model đó, và không việc nào bị mất hay chạy hai lần vì hai kiểu hàng.

#### Scenario: Một máy cũ, một máy mới
- **WHEN** hai máy cùng có một model và một máy chưa cập nhật
- **THEN** việc vẫn chạy như trước; `state`, `ahead` và `wait_seconds` là `null`
