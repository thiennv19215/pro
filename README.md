# Google AI Pro Trial Manager

Công cụ quản lý giả lập MuMu Android 12 song song & kích hoạt gói dùng thử Google AI Pro qua giao diện Web (`http://127.0.0.1:8765`).

## Cách chạy trên mọi máy Windows (Chỉ 1 cú nhấp đúp)

1. Cài đặt **MuMuPlayer 12** trên máy (cài ổ `C:`, `D:`, `E:` đều tự nhận).
2. Nhấp đúp vào file **`Chay_Giao_Dien_Web.bat`** ở ngay thư mục gốc:
   - Nếu máy mới chưa có Python 3 → tự động tải & cài Python 3.11 qua `winget`.
   - Nếu máy chưa có `frida` → tự động cài `frida==16.7.19`.
   - Tự khởi động server và mở trình duyệt vào `http://127.0.0.1:8765`.
3. Trên góc phải giao diện Web có nút **`📌 Ghim nút ra Desktop`** — bấm 1 lần để tạo icon **Google AI Pro Manager** ngoài màn hình chính Windows cho tiện mở lần sau.
