# Bàn giao: 28/12/2026

Kế hoạch nằm ở `KE-HOACH.md`, spec và danh sách việc ở `openspec/changes/`. File này chỉ ghi đang ở đâu và làm gì tiếp.

## Code đang nằm ở đâu

| Nhánh | Nội dung |
|---|---|
| `main` | Bản cũ, chưa đổi |
| `feat/desktop-app` (trên GitHub) | Hàng đợi, mời máy, thay máy chủ |
| `wip/dung-27-12` (chỉ có trên máy phát triển, **chưa đẩy**) | Như trên, thêm trang mới, cài model, chat, ứng dụng và bộ cài |
| `live` (chỉ có trên máy phát triển) | Bản hub đang chạy thật: `feat/desktop-app` cộng trang mới |

## Đã xong

- Trang quản lý mới, trang cài/chuyển/gỡ model, chat thử (Đ1 4.1; Đ2 5.1, 5.2).
- Cài, gỡ, chuyển model; chat, trả chữ dần, embedding (Đ2 3.x, 4.1–4.4, 4.6, 4.7).
- Rà bảo mật phần cài và chạy model, đã sửa hai lỗi tìm được (Đ2 6.1).
- Ứng dụng Windows: chọn vai trò, gõ mã, "Máy này", thay máy chủ, tường lửa, nhận hub cũ. Bộ cài đã dựng được, chưa cài thử ở đâu.

## Đang dở

- **Rà bảo mật ứng dụng (Đ1 5.2)** tìm được hai lỗi nặng và sáu lỗi nhẹ hơn, đang sửa. Chưa đẩy nhánh và chưa phát bộ cài trước khi sửa xong. Bộ cài đã dựng là bản trước khi sửa, phải dựng lại.

Lỗi chat bị treo khi chuyển model đi rồi về ngay đã sửa: 40 trên 40 lần chạy lại đều qua.

## Làm tiếp theo thứ tự

1. Sửa xong các lỗi bảo mật ở trên, chạy lại toàn bộ test, dựng lại bộ cài.
2. Đẩy nhánh để GitHub Actions chạy `tests.yml` và `desktop.yml`: lần đầu có kết quả trên Mac.
3. Đưa bản mới lên hub thật, cài thử một model nhỏ trên GPU.
4. Thử tay bộ cài trên một máy Windows khác: UAC đồng ý và từ chối, SmartScreen, máy chưa có WebView2, nâng cấp, gỡ, nhận hub đang chạy bằng tác vụ thật.
5. README và `release.json` (Đ1 4.2, 4.3), đo trên hai máy (Đ2 4.5).
6. Công thức model nhạc (Đ2 7.x), rồi Flow và Muse trong `services/flow/` (Đ3).

## Phải nhớ

- Chưa thử thật: Mac, GPU, tải từ Hugging Face qua trang, hai máy trong LAN, Tailscale.
- llama.cpp b13368 còn lỗi chưa có bản vá (CVE-2026-160148, chỉ làm dừng model đó). Xem lại trước khi phát hành.
- `run-worker.ps1` không kèm `-Adapters` không còn nghĩa là chỉ D3; cần `-Adapters d3`.
- Không khởi động lại hay thay hub và D3 đang chạy thật khi chưa được chủ dự án đồng ý.
- Repo công khai: không ghi token, tên máy, email. Commit bằng địa chỉ noreply như các commit trước.

## Test

Cả bộ: `.venv/Scripts/python -m pytest -q tests -n 8 --dist worksteal`. Rust: `cargo test` trong `desktop/src-tauri`. Ứng dụng: từng file trong `desktop/tests`, lần lượt vì chúng dùng chung cổng.

## Chờ chủ dự án quyết

1. Bản đầu có kèm Google Flow không? Nếu có, cần cho phép tạo một ảnh thật bằng tài khoản Google.
2. Cho đẩy nhánh lên GitHub và đưa bản mới lên hub thật.
