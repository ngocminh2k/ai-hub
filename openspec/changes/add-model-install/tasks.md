# Tasks

Mỗi task có test: viết test cho các scenario được nêu, chạy và thấy đỏ đúng lý do, rồi mới viết code. Test dùng máy tải Hugging Face giả và `llama-server` giả; không chạm hub thật, không tải trọng số thật.

Cần trước: `add-desktop-app` task 1.1. Mục 3 trở đi cần thêm task 2.2 và 2.3 của đợt đó.

Task nào thêm đường dẫn API thì sửa luôn `docs/API.md`, `docs/openapi.json` và `tests/test_docs.py`. `hub/worker.py`, `gateway/router.py` và `gateway/ui/` mỗi lúc chỉ một người sửa.

## 1. Phép thử trước khi viết

- [x] 1.1 Chạy `llama-server` bản đã ghim với một GGUF nhỏ và đúng dòng lệnh ở mục 8 của `design.md`, chuyển câu trả lời qua NATS theo mục 11; kiểm chứng: có số đo độ trễ đoạn đầu so với gọi thẳng; ngắt khách trước chữ đầu tiên và giữa chừng đều làm model ngừng; giết router cũng vậy. Quá 100 ms thì dừng và sửa mục 11
- [ ] 1.2 Dựng `audiobox` từ thư mục trống chỉ bằng repo và Internet; kiểm chứng: ghi đủ bước vào `recipe.json` nháp, và điểm của một bài nhạc khớp bản đang chạy

## 2. Đọc link và chọn máy (không chạm worker, router)

- [x] 2.1 `hub/hf.py` theo mục 4 và 5: đọc link, chọn cách chạy, bản nén, giấy phép, phần đầu GGUF, ước tính; kiểm chứng: test cho "Cho biết kết quả trước khi tải", "Không chạy code lạ", "Giấy phép được nêu trước khi cài" xanh với dữ liệu thật đã lưu của ít nhất 8 repo: GGUF thường, GGUF chia phần, GGUF có đọc ảnh, embedding, dạng gốc, cần xin quyền, cần code riêng, không ghi giấy phép
- [x] 2.2 `hub/placement.py` theo mục 7; kiểm chứng: test cho "Nói rõ từng máy đủ hay thiếu gì", "Tự chọn máy" và "Người dùng chỉ định được máy" xanh, không cần mạng
- [x] 2.3 `hub/fetch.py` theo mục 6: tải tiếp, chuyển hướng, băm, ổ đĩa, tên file; kiểm chứng: test cho "Máy tự tải và tự kiểm" phần tải và "Không chạy code lạ" phần tên file xanh, gồm máy giả chuyển hướng sang địa chỉ lạ và kiểm token không theo sang CDN

## 3. Chạy và quản lý model

- [x] 3.1 `hub/runner.py`: lớp `Served` với hai kiểu `llama` và `recipe`; kiểm chứng: các test vòng đời của năm adapter cũ xanh khi chạy trên lớp này; test tham số và môi trường của `llama-server` đúng mục 8
- [x] 3.2 `Slot`, `add`, `remove` trong `hub/worker.py` theo mục 9; kiểm chứng: toàn bộ `tests/test_vram_pull.py` và `tests/test_worker_jobs.py` xanh không sửa; test thêm và bớt model trong lúc model khác đang chạy
- [x] 3.3 `hub/models.py`: `want` có `hub_id`, `have`, vòng đối chiếu, kho tự lành; kiểm chứng: test cho "Lệnh đúng hub, đúng máy, đúng lần cài" và "Model khoá vào máy" xanh, gồm xoá cả kho `AIMODELS` sau một lần gỡ, và máy chủ mới cầm `models.json` cũ hơn các máy
- [x] 3.4 Cài: tải bộ chạy, dựng môi trường, chạy thử, đo VRAM; kiểm chứng: test cho "Máy tự tải và tự kiểm" và "Đúng phiên bản đã xem" xanh, gồm tắt worker ở **từng** trạng thái của mục 3
- [x] 3.5 Gỡ và chuyển máy theo mục 10; kiểm chứng: test cho "Gỡ và chuyển máy" xanh, gồm đủ năm dòng trong bảng tình huống và router chết giữa lúc dọn hàng đợi
- [x] 3.6 Token Hugging Face một lần cho cả hub, và máy không nhận lệnh cài; kiểm chứng: test cho "Model cần xin quyền" và "Chủ máy từ chối được" xanh, token không có trong nhật ký, trong kho NATS hay trên đĩa của máy tải

## 4. Đường gọi

- [x] 4.1 Router giữ một kết nối NATS, `ai.wake`, nhớ danh sách 9router theo mục 14; kiểm chứng: test cho "Việc được nhận ngay", "Không chờ nhường khi không có ai để nhường" và "Đọc trạng thái nhanh" xanh, toàn bộ test router cũ vẫn xanh
- [x] 4.2 `/v1/admin/models…` theo mục 13; kiểm chứng: test cho "Quản lý từ máy nào cũng được mà không đè nhau" và mọi `reason` trong bảng xanh, gồm hai lệnh cài cùng lúc và hai trang cùng sửa một model
- [x] 4.3 `ai.http.<install_id>` trong worker theo mục 11; kiểm chứng: test cho "Dùng chung card đồ hoạ an toàn", "Dừng khi khách bỏ đi", "Không để model tự ra mạng" và "Máy chạy model không mở thêm cổng" xanh
- [x] 4.4 Router: tìm tên trong hub trước, trả từng phần, embedding, `/v1/models` ghép `want` theo mục 12; kiểm chứng: test cho "Gọi như OpenAI" và "Không ảnh hưởng model đang có" xanh, gồm ảnh 5 MB và worker chết giữa câu
- [x] 4.6 `hub/line.py` và worker theo mục 16: luật chọn, nhận việc, còn sống, lời gọi thẳng, model cần cả card, D3 hết giờ. **Làm ngay sau 3.2 và 4.1, trước 3.3**; kiểm chứng: test cho mọi scenario của `hub-queue` thuộc phần worker xanh với NATS thật, gồm hai worker cùng tranh một việc, tắt ngang worker giữa việc, và D3 giả trả lời muộn; toàn bộ test worker cũ xanh
- [x] 4.7 Router và API theo mục 16: `state`, `ahead`, `wait_seconds`, `deadline_seconds`, `DELETE`, `X-AI-Client`, sống chung với máy bản cũ; kiểm chứng: test cho phần còn lại của `hub-queue` xanh; toàn bộ test router cũ xanh; đo lại "Việc được nhận ngay"
- [ ] 4.5 Đo trên hai máy thật trong LAN; kiểm chứng: đạt mọi mức của `hub-speed` và mức 100 ms của `hub-llm`, có bảng số

## 5. Trang

- [x] 5.1 Phần "Cài model" ở mục Model theo mục 15: ô dán link, danh sách bản nén, bảng từng máy, tiến độ, thử lại, chuyển máy, gỡ, danh sách công thức; kiểm chứng: test trình duyệt đi hết đường dán link tới sẵn sàng, dùng được bằng bàn phím và trong cửa sổ hẹp; mọi câu trong bảng trạng thái hiện đúng
- [x] 5.2 "Dùng thử" chat được với model của hub; kiểm chứng: test trình duyệt xanh, danh sách không có dòng trùng

## 6. Kiểm và phát hành 1

- [x] 6.1 Nhờ `security-reviewer` xem `hub/hf.py`, `hub/fetch.py`, `hub/models.py`, `hub/runner.py` và đường quản trị; xem lại thông báo bảo mật của llama.cpp từ bản đã ghim; kiểm chứng: không còn lỗi mức CRITICAL hoặc HIGH
- [x] 6.2 Thêm vào `desktop.yml`: cài một GGUF dưới 200 MB rồi chat, chạy bằng CPU trên cả Windows và macOS (máy của GitHub không chứng minh được GPU); kiểm chứng: workflow xanh (xanh ở `51b7e44`; máy Mac của GitHub chạy bằng Metal, không phải CPU)
- [ ] 6.3 Chạy *bài thử người lạ* trên máy có GPU thật và chưa có VC++, thêm một máy thứ hai để kiểm tự chọn và khoá máy; kiểm chứng: đủ bốn bước, không gõ lệnh nào, có ảnh chụp từng bước
- [ ] 6.4 Cài một GGUF trên Mac thật và gọi từ Windows; kiểm chứng: chạy bằng GPU của Mac. Chưa có Mac thì ghi rõ là chưa kiểm, không chặn bản Windows
- [x] 6.5 `README.md`: sửa câu "hub không bao giờ gọi ra internet" (nay có gọi Hugging Face và GitHub khi cài), nêu giới hạn an toàn; kiểm chứng: không còn câu nào trái với code

## 7. Năm model nhạc (không chặn phát hành 1)

- [ ] 7.1 Năm công thức trong `recipes/`; kiểm chứng: test cho "Năm model nhạc cài được từ repo" xanh; chạy thật từng model trên GPU với cùng một bài nhạc
- [ ] 7.2 "Quản lý bằng hub" cho model đã dựng tay; kiểm chứng: scenario "Máy đã dựng tay từ trước" xanh, rồi mới xoá adapter cũ
