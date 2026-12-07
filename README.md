# Truyện → EPUB

Dán link truyện WordPress / Wattpad → tải file EPUB về đọc offline (Kindle, Apple Books, Moon+ Reader, KOReader…).

## Cách chạy
1. Cài Python 3.9+ (https://www.python.org/downloads/ — Windows nhớ tick "Add Python to PATH").
2. Windows: bấm đúp `chay.bat`. macOS: bấm đúp `chay.command` (lần đầu: chuột phải → Open). Linux: `./chay.sh`.
3. Trình duyệt tự mở http://127.0.0.1:5055 → dán link (mỗi dòng một link) → **Chuyển thành EPUB** → **Tải**.
File EPUB cũng được lưu sẵn trong thư mục `epub_output`.

## Link nào dùng được?
- **Wattpad**: link truyện (`wattpad.com/story/123-ten`) hoặc link một chương bất kỳ. Lấy cả bìa, tác giả, mô tả.
- **WordPress**:
  - Link **trang mục lục** (trang liệt kê các chương) → lấy toàn bộ chương.
  - Link **một chương** → app đi theo nút "Chương sau / Next" đến hết.
  - Nếu tự nhận diện sai, chọn chế độ trong *Tuỳ chọn nâng cao*. Mục lục lẫn link thừa thì điền ô "Chỉ lấy link chứa chữ" (vd `chuong`).

## Giới hạn
- Không tải được chương trả phí / khoá / cần đăng nhập, và trang bị Cloudflare chặn bot.
- Ảnh trong chương bị bỏ (chỉ giữ chữ + ảnh bìa).
- Mỗi site WordPress có giao diện khác nhau; nếu một site ra nội dung lẫn rác hoặc thiếu chương, gửi link cho Claude để chỉnh lại cho site đó.
