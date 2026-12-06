# OCR Autofill — MVP

Ứng dụng desktop (Python) gồm 2 phần:

- **Parser**: đọc ảnh trong một thư mục, OCR + trích xuất các trường theo cấu hình, xuất JSON.
- **Autofill**: dùng dữ liệu vừa parse để điền vào form web bằng Playwright, có **Auto Submit** hoặc chế độ **Duyệt / Từ chối** thủ công.

GUI dùng **PySide6**. Số điện thoại do **RapidOCR (ONNXRuntime, CPU)** đọc local. Họ tên viết tay được xử lý theo kiến trúc **provider-agnostic**:

- **Gemini cloud** (khuyến nghị cho auto-submit) — chỉ gửi **vùng crop họ tên**, có quota/cache/backoff. Chỉ kết quả Gemini đạt confidence mới được tự động submit.
- **Ollama local** (fallback offline, miễn phí, không gửi dữ liệu ra ngoài) — chỉ dùng khi Gemini không trả được tên; tên từ Ollama **luôn cần duyệt tay** vì model nhỏ có thể đọc sai hoặc nhại lại ví dụ trong prompt.
- Không bật provider nào: kết quả local vẫn được lưu nhưng họ tên luôn cần duyệt tay.

Xử lý tuần tự từng ảnh; OCR local và model Ollama (nếu dùng) được giải phóng trước khi mở Chromium để giữ RAM thấp.

---

## 1. Yêu cầu môi trường

- Python **3.10+** (đã kiểm tra với 3.14).
- Linux hoặc Windows.
- Khi dùng autofill: cài Chromium cho Playwright.
- RAM mục tiêu: giữ process dưới **~2 GB** trên máy **3 GB**; không chạy Ollama và Chromium cùng lúc.
- Họ tên viết tay: **Gemini API key** (free tier) cho auto-submit; **Ollama** + `glm-ocr:q8_0` (~1.8 GB) là fallback offline tùy chọn.

## 2. Cài đặt

### Linux

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/playwright install chromium
```

> Nếu hệ thống thiếu thư viện hệ điều hành cho Chromium, chạy thêm:
> `sudo .venv/bin/playwright install-deps chromium` (cần quyền sudo).

### Windows (PowerShell)

```powershell
py -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\playwright install chromium
```

## 3. Chạy app

```bash
# Linux
./scripts/dev_run.sh

# Windows
powershell -ExecutionPolicy Bypass -File scripts\dev_run.ps1
```

Hoặc:

```bash
.venv/bin/python -m app.main
```

Lần đầu chạy app sẽ dùng cấu hình mặc định (`ho_ten`, `so_dien_thoai`). Bấm **Lưu cấu hình** để tạo `configs/config.json`.

### Bật Gemini cho họ tên (khuyến nghị để auto-submit)

1. Lấy API key miễn phí tại https://aistudio.google.com/apikey.
2. Mở app → tab **Cấu hình** → mục **Gemini cloud**.
3. Dán key vào ô **API key**, tick **Dùng Gemini cho họ tên (chỉ gửi vùng crop)**.
4. Giữ **Model chính** = `gemini-3.5-flash-lite` (hoặc model free-tier bạn muốn), bấm **Kiểm tra key**.
5. Bấm **Lưu cấu hình**.

Chỉ vùng crop họ tên được gửi lên cloud; SĐT và toàn bộ ảnh phiếu không rời máy. Nếu hết quota/mất mạng, app tự chuyển sang Ollama local (nếu bật) hoặc đánh dấu cần duyệt tay.

### Cài Ollama làm fallback offline (tùy chọn)

```bash
# Cài Ollama theo hướng dẫn tại https://ollama.com/download
ollama pull glm-ocr:q8_0
ollama serve          # nếu chưa chạy nền
```

Sau đó trong tab **Cấu hình → Ollama local**, bật **Ollama local** và bấm **Kiểm tra Ollama**. Tên do Ollama đọc **luôn cần duyệt tay**; đừng dùng Ollama làm nguồn auto-submit.

## 4. Luồng sử dụng

1. Mở tab **Cấu hình**:
   - Nhập URL trang đích (hỗ trợ `https://...` hoặc đường dẫn file HTML).
   - Kiểm tra/sửa key mapping: `key`, tên hiển thị, nhãn trên ảnh (`image_label`), selector/xpath.
   - Dùng **Chọn ô input trên UI** để mở trình duyệt và click trực tiếp vào ô input; selector/xpath sẽ tự điền.
   - Dùng **Chọn nút Submit trên UI** để lấy selector nút submit.
   - Cấu hình **Handwriting OCR**: dán Gemini API key + tick dùng Gemini cho họ tên; Ollama chỉ bật nếu muốn fallback offline. Đặt ngưỡng confidence và giới hạn request/ngày cho Gemini.
   - Bấm **Lưu cấu hình**.
2. Mở tab **Môi trường** để kiểm tra RapidOCR, Playwright Chromium, quyền ghi output/config.
3. Mở tab **Chạy**:
   - Nếu trang đích cần đăng nhập: bấm **Đăng nhập (mở trình duyệt)**, đăng nhập trong cửa sổ Chromium hiện ra rồi **đóng cửa sổ** để lưu phiên vào browser profile. Profile này được dùng lại khi chạy job.
   - Chọn thư mục ảnh.
   - Bật/tắt **Auto Submit**.
   - Bấm **Bắt đầu**.
4. Khi Auto Submit tắt (hoặc dữ liệu thiếu/confidence thấp):
   - App điền form và dừng lại ở bản ghi hiện tại.
   - Kiểm tra ảnh preview + bảng dữ liệu, sửa giá trị nếu cần.
   - Bấm **Duyệt (submit)** hoặc **Từ chối (bỏ qua)**.
   - Nếu submit lỗi, bản ghi vẫn ở trạng thái chờ duyệt để thử lại.

## 5. Cấu hình

File mẫu: `configs/config.example.json`. File chạy thật: `configs/config.json` (được gitignore).

Các nhóm chính:

| Nhóm | Ý nghĩa |
|---|---|
| `source.image_folder` | Thư mục ảnh đầu vào |
| `target.url` | URL/form HTML đích |
| `target.submit` | Selector/xpath nút submit |
| `runtime.auto_submit` | Tự submit khi dữ liệu đủ tin cậy |
| `runtime.headless` | Chạy Chromium ẩn hay hiện |
| `runtime.confidence_threshold` | Ngưỡng confidence tối thiểu |
| `runtime.output_dir` | Thư mục output |
| `runtime.browser_profile_dir` | Profile Chromium (giữ đăng nhập) |
| `handwriting.provider_order` | Thứ tự provider, mặc định `["gemini", "ollama"]` |
| `handwriting.min_confidence` | Ngưỡng confidence để coi kết quả Gemini là đủ tin cậy (Ollama luôn cần duyệt) |
| `handwriting.ollama.*` | Base URL, model, phạm vi ảnh (`full_form`/`name_crop`), batch, keep-alive |
| `handwriting.gemini.*` | API key, model, batch, quota/ngày, ngưỡng riêng; chỉ gửi `name_crop` |
| `keys[]` | Mapping trường ảnh → ô input |

Mỗi key:

```json
{
  "key": "so_dien_thoai",
  "label": "Số điện thoại",
  "image_label": "SĐT HỌC SINH",
  "enabled": true,
  "required": true,
  "input": { "selector": "#phoneInput", "xpath": "//*[@id='phoneInput']" },
  "parse": {
    "value_position": "below",
    "postprocess": ["trim", "digits_only"]
  }
}
```

- `value_position`: `right`, `below`, hoặc `right_or_below`.
- `postprocess`: `trim`, `normalize_spaces`, `digits_only`, `uppercase`, `lowercase`, `normalize_phone`.

### 5.1 Quy tắc chọn nguồn dữ liệu

- **Số điện thoại:** RapidOCR local là nguồn chính (đã đúng 4/4 ảnh mẫu). Nếu local không đọc được/hợp lệ, SĐT từ provider được dùng khi vượt ngưỡng confidence. Nếu local hợp lệ nhưng khác provider, giữ local và ghi chú vào audit log.
- **Họ tên:** Gemini (chỉ crop) là nguồn chính và là nguồn **duy nhất** được auto-accept khi confidence ≥ `handwriting.min_confidence`. Tên từ Ollama/local luôn cần duyệt tay.
- **Fallback:** Gemini lỗi/timeout/hết quota → Ollama local (nếu bật) chỉ nhận crop họ tên → vẫn không đạt thì review tay. Gemini trả tên dù confidence thấp vẫn được giữ và đánh dấu review; Ollama không được ghi đè kết quả Gemini.
- **Cache/quota:** kết quả Gemini được cache theo hash ảnh; quota tính theo ngày giờ Thái Bình Dương (Pacific) và giới hạn `max_requests_per_day`. Hết quota sẽ không gọi cloud nữa.

## 6. Output

Mỗi job tạo một thư mục:

```text
output/<job_id>/
  result.json   # toàn bộ item + fields + confidence + trạng thái
  status.json   # tiến trình hiện tại
  job.log       # log của job
```

`result.json` và `status.json` được ghi lại sau mỗi ảnh/trạng thái để có thể theo dõi hoặc debug.

## 7. Test với sandbox

`sandbox/` là thư mục local (đã gitignore), chứa ảnh và form HTML dùng để test.

```bash
.venv/bin/python scripts/demo_e2e.py
```

Script sẽ:

1. Parse `sandbox/resources/input_img_need_to_parse.jpeg`.
2. Mở form `sandbox/resources/phieu-khao-sat-tay-do.html` bằng Playwright.
3. Điền `ho_ten` và `so_dien_thoai`.
4. Submit và kiểm tra số bản ghi tăng lên.

Kỳ vọng: số điện thoại parse đúng `0799769482`, form nhận đúng giá trị, submit thành công.

Chạy unit test (bỏ qua e2e):

```bash
.venv/bin/python -m pytest -m "not e2e"
```

Chạy tất cả (gồm e2e, cần model OCR + Chromium):

```bash
.venv/bin/python -m pytest
```

Chỉ chạy e2e:

```bash
.venv/bin/python -m pytest -m e2e
```

Đo độ chính xác/tốc độ/RAM của provider handwriting trên 4 ảnh mẫu. Script chạy trong process riêng để đo RAM sạch:

```bash
# Ollama local (name_crop)
.venv/bin/python scripts/bench_name_ocr.py --provider ollama --scope name_crop

# Gemini (cần GEMINI_API_KEY hoặc key trong config), chỉ gửi crop tên
.venv/bin/python scripts/bench_name_ocr.py --provider gemini --gemini-model gemini-3.5-flash-lite
```

Kết quả Ollama local trên máy CPU-only (không GPU): `name_crop` đúng 3/4 tên, ~30s/ảnh, peak RSS ~715 MB; `full_form` ~90s/ảnh. Vì vậy Ollama chỉ dùng làm fallback cần duyệt tay.

Kiểm tra môi trường bằng CLI:

```bash
.venv/bin/python scripts/check_environment.py
```

## 8. Đóng gói

Build **trên từng OS** (không cross-compile):

```bash
# Linux
./scripts/build_linux.sh

# Windows
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

Kết quả: thư mục portable `dist/OCR-Autofill/`. Chạy file `OCR-Autofill` (Linux) hoặc `OCR-Autofill.exe` (Windows) trong thư mục đó.

### 8.1 Bản offline đầy đủ (Ollama + model + Chromium)

Trên máy build, cài sẵn Ollama và pull model, cài Chromium cho Playwright, rồi đóng gói:

```bash
ollama pull glm-ocr:q8_0
.venv/bin/playwright install chromium

.venv/bin/python scripts/build_offline_bundle.py \
  --app-dist dist/OCR-Autofill \
  --ollama-bin "$(command -v ollama)" \
  --models-dir ~/.ollama/models \
  --platform linux \
  --archive
```

Kết quả `dist/offline/linux/` gồm `OCR-Autofill/` (app + `ollama/ollama` + `ollama/models/` + `playwright-browsers/`), `run.sh` và `install.sh`. Trên Windows dùng `--platform windows --ollama-bin C:\...\ollama.exe` rồi biên dịch `packaging/windows/installer.iss` bằng Inno Setup.

Lưu ý:

- `configs/`, `output/`, `.browser_profile/` được tạo cạnh file chạy khi dùng bản build.
- App tự dò `ollama/ollama` và `playwright-browsers/` cạnh file chạy. Nếu có Ollama bundled, app start/stop sidecar với `OLLAMA_MODELS`, `OLLAMA_HOST`, `OLLAMA_KEEP_ALIVE=0`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`; nếu máy đã chạy `ollama serve` thì dùng server đó.
- Không dùng one-file vì model ~1.8 GB sẽ giải nén vào temp mỗi lần chạy.
- Có thể override đường dẫn bằng `OCR_AUTOFILL_OLLAMA_BIN`, `OCR_AUTOFILL_OLLAMA_MODELS` hoặc `PLAYWRIGHT_BROWSERS_PATH`.

## 9. Cấu trúc code

```text
app/
  main.py                 # entrypoint GUI
  services/
    config_store.py       # load/save config
    job_runner.py         # orchestration parse -> fill -> review/submit
    picker_runner.py      # mở browser để chọn phần tử
    environment_check.py  # kiểm tra runtime
  ui/
    main_window.py        # màn hình chính
    key_dialog.py         # sửa key mapping
    environment_tab.py    # tab Môi trường
parser/
  service.py, preprocess.py, ocr_engine.py, extractor.py, postprocess.py
  handwriting/
    base.py             # protocol + FormExtraction
    ollama.py           # Ollama provider (package + HTTP fallback)
    gemini.py           # Gemini provider (name crop only)
    sidecar.py          # tự start/stop Ollama bundled (installer offline)
    service.py          # batch/cache/quota/fallback orchestrator
    prompts/            # prompt full_form_vi.txt + name_crop_vi.txt
autofill/
  browser.py, service.py, selectors.py
shared/
  models.py, constants.py, paths.py
configs/config.example.json
scripts/
  dev_run.*, build_linux.*, build_windows.*, demo_e2e.py, check_environment.py
  diagnose_batch.py, bench_name_ocr.py, build_offline_bundle.py
packaging/
  ocr_autofill.spec, windows/installer.iss
```

## 10. Giới hạn đã biết của MVP

- Chỉ hỗ trợ 1 form đích + profile `default`.
- Chữ viết tay (đặc biệt họ tên) có thể đọc sai. Provider handwriting là nguồn chính; không có provider thì họ tên luôn `needs_review`.
- Auto Submit chỉ chạy khi tất cả field bắt buộc có giá trị, không bị `needs_review`, và confidence ≥ ngưỡng.
- Chất lượng Ollama `glm-ocr:q8_0` với tiếng Việt có dấu trên CPU-only: `name_crop` đúng 3/4 ảnh mẫu nhưng ~30s/ảnh, `full_form` ~90s/ảnh; confidence model không đáng tin (có thể nhại ví dụ prompt). Vì vậy tên Ollama luôn `needs_review`.
- Free tier Gemini có thể thay đổi quota/giới hạn model; app có cache + giới hạn ngày và luôn có fallback local/review.
- Xác minh submit ở mức MVP: click thành công + kiểm tra bộ đếm của form sandbox nếu có; với trang thật, cần bổ sung kiểm tra theo DOM/URL nếu muốn chặt hơn.
