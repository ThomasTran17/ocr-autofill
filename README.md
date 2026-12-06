# OCR Autofill — MVP

Ứng dụng desktop Python (PySide6) gồm 2 phần:
- **Parser**: đọc ảnh theo thư mục bằng **RapidOCR (local ONNXRuntime)** cho các trường in/số điện thoại và **Gemini (chỉ gửi vùng crop)** cho chữ viết tay.
- **Autofill**: điền dữ liệu lên form web qua **Playwright** với chế độ **Auto Submit** hoặc **Duyệt / Từ chối** thủ công.

## Cài đặt

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/playwright install chromium
```

Trên Windows (PowerShell):

```powershell
py -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\playwright install chromium
```

## Chạy ứng dụng

```bash
./scripts/dev_run.sh          # hoặc .venv/bin/python -m app.main
```

1. Mở tab **Cấu hình**: nhập URL trang đích, key mapping (`selector`/`xpath`, `image_label`), nút submit, và tùy chọn bật **Gemini** (dán API key từ https://aistudio.google.com/apikey) rồi bấm **Lưu cấu hình**.
2. Mở tab **Môi trường** để kiểm tra RapidOCR, Playwright Chromium và quyền ghi.
3. Mở tab **Chạy**: chọn thư mục ảnh, bật/tắt **Auto Submit**, bấm **Bắt đầu** và dùng **Duyệt / Từ chối** khi cần đối soát.

## Kiểm thử & đóng gói

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q -m "not e2e"
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q -m e2e
./scripts/build_linux.sh
```
