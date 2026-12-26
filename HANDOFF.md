# Bàn giao: 27/12/2026

Đã dừng mọi việc theo yêu cầu. Kế hoạch nằm ở `KE-HOACH.md`, spec ở `openspec/changes/`. File này chỉ ghi đang ở đâu và làm gì tiếp.

## Code đang nằm ở đâu

| Nhánh | Nội dung |
|---|---|
| `main` | Chưa đổi, vẫn là bản cũ |
| `feat/desktop-app` (đã đẩy lên GitHub, `e756e4c`) | Phần đã xong và đã kiểm |
| `wip/dung-27-12` (chỉ có trên máy này, **chưa đẩy**) | Như trên, thêm phần dở dang ghi bên dưới |

Hub đang chạy thật vẫn là bản cũ, chưa bị đụng tới. Vì thế trang ở cổng 8131 vẫn là giao diện cũ.

## Đã xong

- Hàng đợi công bằng, xem hàng, huỷ việc đang chờ (Đ2 4.6, 4.7).
- Mời máy bằng mã, Tailscale, thay máy chủ, tải công cụ đã ghim (Đ1 2.1–2.3, 2.5–2.10).
- Đọc link Hugging Face, chọn máy, tải file, chạy llama-server (Đ2 2.x, 3.1, 3.2, 4.1).
- Mẫu giao diện đã duyệt: `openspec/changes/add-desktop-app/mockup.html`.
- Spec đã đổi để Flow/Muse nằm hẳn trong repo này. **Chưa viết code cho phần đó.**

## Dở dang (nhánh `wip/dung-27-12`)

| Việc | Tới đâu | Còn lại |
|---|---|---|
| Trang quản lý mới (Đ1 4.1): `gateway/ui/`, `tests/test_ui*.py`, `tests/ui/` | Viết xong, test trang xanh, gồm test trình duyệt | Chạy lại cả bộ test (bị dừng giữa chừng), người điều phối xem lại hình rồi đánh dấu task |
| Khung ứng dụng (Đ1 3.1–3.3): `desktop/` | Xong trên Windows | Chạy trên Mac |
| Chọn vai trò, gõ mã, "Máy này", biến thành máy chủ (Đ1 3.4, 3.5, 3.9): `desktop/` | Gần xong. Rust 25 test xanh, test cửa sổ xanh. Người làm báo ghép máy và thay máy chủ chạy được với tiến trình thật (chưa kiểm lại sau khi dừng) | Chữ "2,2 GB" bị cắt trên khối hẹp có thể chưa sửa xong; kiểm kiểu cho Mac; chạy lại `test_shell.py`, `test_real_hub.py`; xem lại rồi đánh dấu |
| Chat với model trong LAN (Đ2 4.3, 4.4): `hub/serve.py`, `gateway/router.py`, `gateway/d3_gateway.py`, `tests/test_serve.py` | Đã viết, chưa nối vào worker | **25 test trong `test_serve.py` đang đỏ**, đều vì `Worker._open` chưa gọi `serve.open` (báo `model_offline`). Nối xong mới biết phần này đúng chưa |
| Cài, gỡ, chuyển model (Đ2 3.3–3.6, 4.2) | Mới đọc xong, **chưa có dòng code nào** | Làm từ đầu: `hub/models.py`, `gateway/models_admin.py`, sửa `hub/worker.py`, `hub/registry.py` |

Chỗ nối giữa hai việc cuối (đã chốt):
- `gateway/models_admin.py`: `ROUTES`, `async handle(nc, method, path, body, source) -> (status, dict)`, `async wanted(nc) -> list[dict]` (name, install_id, kind, machines kèm state, ever_ready).
- `hub/serve.py`: `async open(worker, slot) -> list` các subscription. `Worker._open` gọi nó cho model do hub cài.
- Nhịp báo của máy thêm `"install-v1"` vào `features`.

## Test

Chạy cả bộ: `.venv/Scripts/python -m pytest -q tests -n 6 --dist worksteal`. Rust: `cargo test` trong `desktop/src-tauri`. Test ứng dụng: `pytest desktop/tests`.

Lúc dừng, chỉ chạy các phần liên quan, chưa chạy cả bộ:
- `test_serve`, `test_ui`, `test_ui_browser`: 71 đạt, 25 hỏng (đều ở `test_serve.py`).
- `test_line`, `test_docs`, router và gateway: 315 đạt.
- `cargo test`: 25 đạt, 1 bỏ qua. `test_window.py` và `test_bundle.py`: 4 đạt, 1 bỏ qua.

GitHub Actions cho `e756e4c` (lượt 52009738307):
- Windows **đỏ**: 1486 đạt, 13 bỏ qua, 1 hỏng là `test_back_to_back_jobs_on_a_private_nats_server` (`tests/test_vram_pull.py:594`). Một việc `m2` chạy ở chỗ test chờ `m1`. Trên máy này test đó xanh. Chưa tìm nguyên nhân: có thể test phụ thuộc tốc độ máy, cũng có thể là lỗi thứ tự thật.
- Mac: vẫn đang xếp hàng, chưa có kết quả.

## Làm tiếp theo thứ tự

1. Tìm nguyên nhân test hỏng trên Actions; xem kết quả Mac.
2. Hoàn tất trang quản lý và màn hình ứng dụng, chạy cả bộ test, đánh dấu task.
3. Cài/gỡ/chuyển model, nối `serve.open`, cho `test_serve.py` xanh.
4. Trang cài model và chat thử (Đ2 5.x), rồi công thức model nhạc (Đ2 7.x).
5. Bộ cài: nhận hub cũ, tường lửa, `.dmg` (Đ1 3.6–3.8), workflow từ `desktop/ci-draft.yml`, README (Đ1 4.2, 4.3, 5.x).
6. Flow, rồi Muse, trong `services/flow/` (Đ3).

## Phải nhớ

- **Chặn phát hành:** bước tường lửa Đ1 3.7. Ứng dụng hiện chỉ nghe ở `127.0.0.1` tới khi có dấu cho phép LAN (`lan()` trong `desktop/src-tauri/src/config.rs`).
- Chưa thử thật: Mac, hai máy trong LAN, Tailscale, D3, GPU, khay hệ thống, tự chạy cùng máy.
- Hub chạy bằng tác vụ Windows cũ không tự dừng hẳn khi bị thay.
- Gỡ model phải gọi `Desk.remove` và `model_removed`, hiện chưa có.
- `run-worker.ps1` không kèm `-Adapters` không còn nghĩa là chỉ D3; cần `-Adapters d3`.
- Không khởi động lại hay thay hub và D3 đang chạy thật khi chưa được chủ dự án đồng ý. Test không dùng GPU.
- Repo công khai: không ghi token, tên máy, email. Commit bằng địa chỉ noreply như các commit trước.

## Chờ chủ dự án quyết

1. Bản đầu có kèm Google Flow không? Nếu có, cần cho phép tạo một ảnh thật bằng tài khoản Google của bạn.
2. Khi nào được thay hub đang chạy thật bằng bản mới?
