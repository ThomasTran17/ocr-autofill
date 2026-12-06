# SPEC — OCR Autofill

> Tài liệu đặc tả cho dự án OCR Autofill.  
> Mục tiêu của spec: đủ rõ để triển khai MVP, đồng thời có cấu trúc dễ mở rộng/sửa đổi khi yêu cầu thay đổi.

---

## 0. Thông tin tài liệu

| Trường | Giá trị |
|---|---|
| Tên dự án | OCR Autofill |
| Phiên bản spec | 0.1.3 |
| Trạng thái | MVP đã triển khai (GUI, parser hybrid, autofill, test, build PyInstaller) |
| Nền tảng đích | Linux, Windows |
| Ngôn ngữ chính | Python |
| Kiểu ứng dụng | Desktop app (đóng gói thành file chạy được) |

### 0.1 Lịch sử thay đổi
| Phiên bản | Ngày | Mô tả |
|---|---|---|
| 0.1.0 | 2026-12-05 | Khởi tạo spec MVP theo hướng desktop app (không extension) |
| 0.1.1 | 2026-12-05 | Chốt quyết định MVP: 1 form/profile mặc định, submit selector cấu hình được, field `ho_ten`+`so_dien_thoai`, cùng mẫu biểu mẫu, output `result.json` + `status.json` |
| 0.1.2 | 2026-12-05 | Triển khai MVP: PySide6 GUI, RapidOCR parser, Playwright autofill + picker + login profile, review Duyệt/Từ chối, environment check, test và build PyInstaller |
| 0.1.4 | 2026-12-06 | Hybrid handwriting: Gemini crop-only cho họ tên (auto-submit khi confidence đạt), Ollama local offline fallback (luôn cần duyệt), prompt tách theo provider/scope, crop nhỏ được upscale, chặn model nhại prompt |

### 0.2 Quy ước đọc spec
- **MUST**: bắt buộc trong MVP.
- **SHOULD**: nên có, có thể làm sau nếu ảnh hưởng tiến độ.
- **MAY**: tùy chọn/mở rộng.
- Khi thay đổi quyết định kiến trúc, cập nhật mục **8. Quyết định & Ràng buộc** và mục liên quan.

---

## 1. Mục tiêu & Phạm vi

### 1.1 Mục tiêu
Xây dựng một ứng dụng desktop gồm 2 module chính:
- **Parser**: phân tích ảnh trong thư mục, trích xuất thông tin theo cấu hình và xuất JSON.
- **Autofill**: dùng dữ liệu JSON để điền vào form web UI, có cơ chế đối soát và duyệt thủ công.

Ứng dụng giúp giảm nhập liệu thủ công nhưng vẫn đảm bảo người dùng kiểm soát được dữ liệu trước khi submit.

### 1.2 Phạm vi MVP (In-scope)
- Chọn thư mục chứa ảnh đầu vào.
- Parse ảnh theo các key cấu hình.
- Hiển thị tiến trình xử lý và ảnh đang xử lý.
- Điền form web tự động theo mapping key -> ô input.
- Bật/tắt Auto Submit.
- Khi tắt Auto Submit: có nút **Duyệt** (submit hộ) và **Từ chối** (bỏ qua bản ghi).
- Cấu hình key: chọn ô input trên UI web + khai báo nhãn trường trong ảnh (`image_label`).
- Cấu hình nút Submit trên UI web (chọn selector/xpath, không hardcode).
- MVP dùng **1 form web đích** và **1 profile mặc định** (`default`).
- Field MVP bắt buộc: `ho_ten`, `so_dien_thoai`.
- Họ tên viết tay dùng kiến trúc provider-agnostic: Gemini cloud (chỉ gửi crop họ tên) là nguồn chính để auto-submit; Ollama local là fallback offline và luôn cần duyệt tay.
- Quản lý quota/cache/backoff cho provider cloud miễn phí.
- Chạy được trên Linux và Windows (đóng gói dạng file/app chạy được).

### 1.3 Ngoài phạm vi MVP (Out-of-scope)
- Extension trình duyệt.
- Đào tạo model OCR riêng.
- Hỗ trợ CAPTCHA/anti-bot nâng cao.
- Quản lý người dùng/phân quyền/cloud sync.
- Xử lý song song nhiều ảnh (MVP ưu tiên tuần tự để dễ đối soát và tiết kiệm RAM).
- Tự host VLM lớn; chỉ dùng model nhỏ chạy CPU qua Ollama hoặc cloud miễn phí.

### 1.4 Giả định
- Ảnh đầu vào là ảnh chụp giấy tờ/biểu mẫu, có thể chứa **chữ in và chữ viết tay**.
- Ảnh mẫu thực tế dùng trong MVP có **cùng mẫu biểu mẫu** (bố cục/nhãn trường tương đối ổn định).
- Người dùng có thể đối soát và duyệt thủ công khi độ tin cậy thấp.
- Trang web đích là **1 form cố định** (MVP) và có thể tự động hóa bằng Playwright (không bị chặn automation nặng).

---

## 2. Kiến trúc tổng thể

### 2.1 Kiến trúc đề xuất
```text
+--------------------------- Desktop App (Python) ---------------------------+
| GUI (PySide6)                                                             |
|  - Chọn folder, cấu hình key, tiến trình, preview ảnh, Duyệt/Từ chối      |
|                                                                           |
|  +-------------------+      +---------------------+      +---------------+  |
|  | Parser Module     | ---> | Job/Result Store    | ---> | Autofill      |  |
|  | (OpenCV + OCR)    |      | (JSON + state)      |      | (Playwright)  |  |
|  +-------------------+      +---------------------+      +---------------+  |
|           ^                                                     |          |
|           |                                                     v          |
|      [Image Folder]                                      [Target Web Form] |
+---------------------------------------------------------------------------+
```

### 2.2 Nguyên tắc thiết kế
- **Tách module rõ ràng**: `parser` không phụ thuộc GUI; `autofill` không phụ thuộc OCR.
- **Contract bằng schema**: giao tiếp giữa module qua model/schema JSON thống nhất.
- **Cloud tối thiểu**: SĐT xử lý local; chỉ gửi **crop họ tên** lên cloud khi người dùng bật Gemini. Ollama local là fallback offline nhưng không auto-submit.
- **Fail-safe**: lỗi 1 ảnh hoặc 1 provider không làm hỏng cả job.
- **Dễ thay thế**: OCR engine và browser automation có interface để thay thế.

### 2.3 Quyết định kỹ thuật (MVP)
| Hạng mục | Lựa chọn | Lý do |
|---|---|---|
| GUI | PySide6 (Qt) | Desktop native, dễ đóng gói Linux/Windows |
| Parser OCR | RapidOCR (ONNXRuntime, CPU) + OpenCV | Free, nhẹ RAM, đủ tốt cho chữ in/biểu mẫu; SĐT local đạt 4/4 ảnh mẫu |
| Handwriting local | Ollama + `glm-ocr:q8_0` (tùy chọn) | Free, offline, không quota; ~1.8GB model chạy CPU |
| Handwriting cloud | Gemini free tier (tùy chọn) | Nguồn chính cho họ tên: chỉ gửi crop, confidence đạt thì auto-submit |
| Autofill | Playwright (Python API) | Ổn định theo DOM, chạy nền, không chiếm chuột |
| Dữ liệu trao đổi | JSON (`config/result/status`) | Dễ debug, dễ mở rộng |
| Đóng gói | PyInstaller (MVP) | Đơn giản, phổ biến |

> Có thể thay đổi lựa chọn ở mục này mà không phá vỡ toàn bộ spec, miễn là giữ nguyên contract dữ liệu và interface module.

---

## 3. Cấu trúc dự án đề xuất

```text
ocr-autofill/
  SPEC.md
  pyproject.toml
  README.md
  app/                         # GUI + orchestration
    __init__.py
    main.py                    # entrypoint
    ui/                        # màn hình/widget
    controllers/               # điều phối GUI <-> services
    services/                  # job runner, config store
  parser/                      # module parser
    __init__.py
    service.py                 # parse folder/job
    preprocess.py              # OpenCV pipeline
    ocr_engine.py              # interface + RapidOCR impl
    extractor.py               # map OCR text -> fields theo key
    postprocess.py             # normalize theo kiểu field
    handwriting/               # provider-agnostic handwriting OCR
      base.py                  # protocol + FormExtraction
      ollama.py                # Ollama provider (package + HTTP fallback)
      gemini.py                # Gemini provider (name crop only)
      service.py               # batch/cache/quota/fallback orchestrator
      prompts/                 # full_form_vi.txt, name_crop_vi.txt (Ollama), name_crop_gemini_vi.txt
  autofill/                    # module autofill
    __init__.py
    service.py                 # fill/submit flow
    browser.py                 # Playwright session/context
    picker.py                  # chế độ chọn ô input trên web
    selectors.py               # selector/xpath resolver
  shared/                      # contract dùng chung
    __init__.py
    models.py                  # pydantic/dataclass models
    schema/                    # JSON schema (nếu cần)
    constants.py               # enum trạng thái
  configs/
    config.example.json
  tests/
    parser/
    autofill/
    app/
  scripts/
    dev_run.*
    build_linux.*
    build_windows.*
```

### 3.1 Quy tắc phụ thuộc
- `shared` không phụ thuộc `app/parser/autofill`.
- `parser` và `autofill` không import GUI.
- `app` được phép import `parser`, `autofill`, `shared`.

---

## 4. Module Parser (Python)

### 4.1 Trách nhiệm
- Quét thư mục ảnh đầu vào.
- Tiền xử lý ảnh (OpenCV) để tăng chất lượng OCR.
- OCR theo vùng/trường (field-level) dựa trên cấu hình key.
- Hậu xử lý/chuẩn hóa giá trị.
- Xuất kết quả JSON và cập nhật trạng thái tiến trình.

### 4.2 Đầu vào
- `source_dir`: đường dẫn thư mục ảnh.
- `keys[]`: cấu hình trường cần trích xuất (tối thiểu có `key`, `image_label`).
- Tùy chọn runtime (ngưỡng confidence, scale ảnh, ngôn ngữ OCR...).

### 4.3 Đầu ra
- Kết quả parse dạng JSON (theo job và theo ảnh).
- Trạng thái job/ảnh cho GUI hiển thị tiến trình.

### 4.4 Pipeline xử lý (MVP)
1. **Discover**: liệt kê ảnh hợp lệ (`.jpg`, `.jpeg`, `.png`, `.webp`, `.bmp`, `.tif`, `.tiff`), sắp xếp ổn định theo tên.
2. **Load**: đọc ảnh bằng OpenCV.
3. **Preprocess**:
   - resize cạnh dài về 1280–1600px (cấu hình được)
   - deskew/rotate nếu nghiêng
   - tăng tương phản/denoise nhẹ
   - adaptive threshold/binarize (chỉ khi cần)
4. **Locate field region**:
   - tìm `image_label` trong ảnh (OCR layout + fuzzy/contains match)
   - suy ra vùng giá trị (right/below/box gần nhãn) theo rule
   - fallback: OCR toàn ảnh và tìm theo anchor text
5. **OCR field value**: chạy OCR trên crop vùng giá trị (local).
6. **Handwriting provider** (tùy chọn): gửi ảnh/crop cho provider theo `handwriting.provider_order`; Gemini đọc crop họ tên trước, Ollama local chỉ fallback khi Gemini không trả được tên. Chỉ kết quả Gemini đạt confidence mới auto-submit; Ollama/local luôn cần duyệt. Merge với kết quả local theo quy tắc confidence.
7. **Postprocess**: chuẩn hóa theo kiểu field.
8. **Emit result**: ghi JSON + cập nhật trạng thái.

### 4.5 Yêu cầu phi chức năng cho parser
- **RAM mục tiêu**: giữ process **< ~2 GB** trên máy **3 GB**; đỉnh không vượt 2.4 GB khi dùng Ollama.
- **Xử lý tuần tự**: 1 ảnh tại một thời điểm (`workers=1`).
- **Giải phóng bộ nhớ**: `release()` OCR + unload Ollama (`keep_alive=0`) + `gc.collect()` trước khi mở Chromium; đóng browser giữa các batch.
- **Không crash cả job** khi 1 ảnh lỗi hoặc 1 provider lỗi.
- **Không cần nhanh**; ưu tiên độ chính xác và ổn định.
- **Miễn phí**: local mặc định; cloud chỉ dùng free tier và có quota/cache.

### 4.6 Chiến lược độ chính xác (chữ in + chữ viết tay)
- MUST ưu tiên **OCR theo vùng trường** thay vì OCR toàn trang một lần.
- MUST giữ ảnh gốc để đối soát; chỉ dùng ảnh tiền xử lý cho OCR.
- SHOULD lưu `confidence` theo từng field.
- SHOULD đánh dấu field cần review khi confidence thấp hoặc trống.
- SHOULD cho phép cấu hình hậu xử lý theo key (digits-only, date format, uppercase...).
- MAY hỗ trợ template vùng cố định (tọa độ crop theo mẫu biểu mẫu) cho độ chính xác cao hơn ở phiên bản sau.

#### Quy tắc hybrid đã chốt
- **SĐT**: RapidOCR local là nguồn chính. Local hợp lệ → giữ local kể cả khi provider khác (chỉ ghi audit). Local không hợp lệ/không đọc được → dùng SĐT provider nếu confidence đạt.
- **Họ tên**: provider là nguồn chính. Auto-accept khi `confidence >= handwriting.min_confidence`.
- Kết quả local không có provider → luôn `needs_review` cho họ tên.
- Local/cloud similarity chỉ ghi chú, **không** chặn kết quả cloud có confidence cao (vì local handwriting thường rác).
- Cache theo `hash ảnh + provider + model + scope + prompt version`; quota Gemini tính theo ngày Pacific; lỗi 429 có backoff và giảm batch.

> Ghi chú: chữ in trên biểu mẫu có thể đạt độ chính xác tốt. Chữ viết tay tiếng Việt viết tự do có thể dao động; vì vậy hệ thống phải có bước đối soát/duyệt.

### 4.7 Interface OCR engine (để dễ thay thế)
```text
OCR engine MUST implement:
- load() -> None
- recognize(image, region=None, options=None) -> OcrResult(text, confidence, blocks[])
- name() -> str
```
Triển khai MVP: `RapidOcrEngine`. Có thể thêm `TesseractEngine` sau mà không đổi parser service.

### 4.8 Interface handwriting provider (để dễ thay thế)
```text
HandwritingProvider MUST implement:
- extract(images: list[bytes], prompt: str) -> list[FormExtraction]
- test_connection() -> str
- release() -> None
- thuộc tính: name, model, image_scope (full_form | name_crop), batch_size
```

Triển khai MVP:
- `OllamaProvider`: ưu tiên package `ollama`, fallback HTTP `/api/chat`; `release()` gọi `/api/generate` với `keep_alive=0`.
- `GeminiProvider`: chỉ nhận `name_crop`; dùng `responseMimeType=application/json`.

`HandwritingService` chịu trách nhiệm batch, cache, quota, rate limit, retry/backoff và fallback giữa provider; parser chỉ merge kết quả cuối.

---

## 5. Module Autofill (Python + Playwright)

### 5.1 Trách nhiệm
- Mở trang web đích bằng browser do Playwright điều khiển.
- Điền dữ liệu từ JSON vào form theo mapping.
- Hỗ trợ chế độ chọn ô input trên trang để lưu selector/XPath cho key.
- Thực hiện submit hoặc chờ duyệt thủ công.
- Báo trạng thái cho GUI (đang điền, chờ duyệt, đã submit, lỗi...).

### 5.2 Cơ chế hoạt động
- Dùng **Playwright Python API** (không cần viết mã JS riêng trong repo).
- Chạy trong browser context do Playwright quản lý:
  - **Headless**: chạy nền.
  - **Headed**: mở cửa sổ để người dùng quan sát/chọn input; **không chiếm chuột/bàn phím hệ điều hành**.
- Ưu tiên locator theo `selector` (CSS) và fallback `xpath`.

### 5.3 Chế độ chọn ô input (key mapping picker)
Khi người dùng bấm “Chọn ô input trên UI” cho một key:
1. App đảm bảo browser Playwright đang mở trang đích.
2. App bật chế độ picker (inject script tạm qua Playwright để highlight và bắt click phần tử).
3. Người dùng click ô input trên trang.
4. App nhận metadata phần tử và lưu vào config:
   - `selector` (ưu tiên)
   - `xpath` (fallback)
   - `tag`, `type`, `name`, `id`, `placeholder`, `label_text` (nếu có)
   - `url_pattern`/`domain`
5. App tắt picker.

**Quy tắc lưu vị trí:**
- MUST ưu tiên selector/XPath ổn định.
- MAY lưu tọa độ màn hình chỉ như fallback tùy chọn (không khuyến nghị, mặc định tắt).

### 5.4 Luồng điền form
1. Nhận `record` (dữ liệu 1 ảnh/bản ghi) và `mapping keys`.
2. Với mỗi key enabled:
   - resolve element bằng selector/xpath
   - điền giá trị (clear + type/fill)
   - xác minh value sau khi điền (nếu có thể)
3. Nếu thiếu field bắt buộc hoặc không tìm thấy input: đánh lỗi bản ghi.
4. Nếu `auto_submit = true`: submit ngay.
5. Nếu `auto_submit = false`: chuyển trạng thái `filled_waiting_review` và chờ người dùng bấm **Duyệt** hoặc **Từ chối**.

### 5.5 Nút Duyệt / Từ chối
- **Duyệt** (MUST): chỉ khả dụng khi bản ghi đang `filled_waiting_review`; thực hiện click submit bằng selector/xpath đã cấu hình trong `target.submit`.
- **Từ chối** (MUST): không submit; đánh dấu bản ghi `skipped`; chuyển sang bản ghi tiếp theo.
- Nếu chưa cấu hình submit selector hoặc không tìm thấy nút submit: MUST báo lỗi rõ ràng và giữ trạng thái `filled_waiting_review` (không chuyển bản ghi).

---

## 6. Giao diện người dùng (GUI) — yêu cầu chức năng

### 6.1 Bố cục menu chính (MVP)
GUI MUST có các khu vực sau:

1. **Nguồn ảnh**
   - Nút chọn folder ảnh
   - Hiển thị đường dẫn folder đang chọn
   - Nút bắt đầu parse/chạy job

2. **Tiến trình xử lý**
   - Progress bar
   - Text `đã xử lý / tổng`
   - Trạng thái hiện tại (`parsing`, `filling`, `waiting_review`, `submitted`, `error`...)

3. **Đối soát ảnh đang xử lý**
   - Preview ảnh hiện tại (thumbnail/lớn vừa đủ)
   - Tên file ảnh
   - (SHOULD) hiển thị bảng dữ liệu field đã parse + confidence

4. **Điều khiển Auto Submit**
   - Toggle bật/tắt Auto Submit
   - Hiển thị trạng thái rõ ràng: ON/OFF

5. **Thao tác thủ công khi tắt Auto Submit**
   - Nút **Duyệt**
   - Nút **Từ chối**
   - Quy tắc: chỉ bật khi có bản ghi đang chờ duyệt

6. **Cấu hình Keys**
   - Danh sách keys
   - Thêm/Sửa/Xóa key
   - Mỗi key có:
     - `key` (định danh, ví dụ `ho_ten`)
     - `label` hiển thị
     - `image_label` (nhãn trong ảnh, ví dụ “Họ và tên”)
     - thông tin ô input đích (selector/xpath/url_pattern)
     - nút **Chọn ô input trên UI**

7. **Cấu hình Submit (MVP)**
   - Hiển thị selector/xpath của nút submit hiện tại
   - Nút **Chọn nút Submit trên UI** (dùng cơ chế picker tương tự key input)
   - Cảnh báo nếu chưa cấu hình submit khi bật Auto Submit hoặc khi bấm Duyệt

### 6.2 Hành vi UI bắt buộc
- MUST disable **Duyệt/Từ chối** khi không có bản ghi ở trạng thái `filled_waiting_review`.
- MUST hiển thị lỗi rõ ràng (không đọc được folder, OCR lỗi, không tìm thấy input, không tìm thấy nút submit, submit thất bại...).
- MUST cho phép người dùng thấy ảnh đang xử lý để đối soát trước/đang lúc duyệt.
- MUST cho phép cấu hình selector nút submit trên UI (không hardcode).
- SHOULD có nút Tạm dừng/Tiếp tục job.
- SHOULD có log panel ngắn gọn cho người dùng cuối.

---

## 7. Contract dữ liệu (JSON)

> Đây là phần quan trọng để dễ sửa đổi/mở rộng. Các module giao tiếp qua JSON theo schema dưới đây.

### 7.1 Config (`config.json`)

```json
{
  "version": 1,
  "profile_name": "default",
  "source": {
    "image_folder": "D:/ho_so/anh",
    "recursive": false
  },
  "target": {
    "url": "https://example.com/form",
    "url_pattern": "https://example.com/*",
    "submit": {
      "selector": "button[type='submit']",
      "xpath": "//*[@id='submit-btn']"
    }
  },
  "runtime": {
    "auto_submit": false,
    "headless": false,
    "ocr_engine": "rapidocr",
    "language": ["vi", "en"],
    "max_image_side_px": 1600,
    "confidence_threshold": 0.75
  },
  "handwriting": {
    "provider_order": ["gemini", "ollama"],
    "min_confidence": 0.85,
    "min_similarity": 0.45,
    "cache_enabled": true,
    "ollama": {
      "enabled": true,
      "base_url": "http://127.0.0.1:11434",
      "model": "glm-ocr:q8_0",
      "image_scope": "name_crop",
      "batch_size": 1,
      "keep_alive": "5m",
      "timeout_seconds": 120,
      "num_ctx": 4096,
      "manage_sidecar": true,
      "startup_timeout_seconds": 60,
      "prompt_file": ""
    },
    "gemini": {
      "enabled": false,
      "api_key": "",
      "model": "gemini-3.5-flash-lite",
      "fallback_model": "",
      "image_scope": "name_crop",
      "batch_size": 10,
      "max_requests_per_day": 100,
      "max_requests_per_minute": 10,
      "timeout_seconds": 60,
      "min_confidence": 0.85,
      "prompt_file": ""
    }
  },
  "keys": [
    {
      "key": "ho_ten",
      "label": "Họ tên",
      "image_label": "Họ và tên",
      "enabled": true,
      "required": true,
      "input": {
        "selector": "input[name='full_name']",
        "xpath": "//*[@id='full_name']",
        "url_pattern": "https://example.com/*"
      },
      "parse": {
        "match_strategy": "contains",
        "value_position": "right_or_below",
        "postprocess": ["trim", "normalize_spaces"]
      }
    },
    {
      "key": "so_dien_thoai",
      "label": "Số điện thoại",
      "image_label": "Số điện thoại",
      "enabled": true,
      "required": true,
      "input": {
        "selector": "input[name='phone']",
        "xpath": "//*[@id='phone']",
        "url_pattern": "https://example.com/*"
      },
      "parse": {
        "match_strategy": "contains",
        "value_position": "right_or_below",
        "postprocess": ["trim", "digits_only", "normalize_spaces"]
      }
    }
  ]
}
```

#### Quy tắc validate config
- `version` MUST tồn tại.
- `profile_name` MUST tồn tại (MVP dùng `default`).
- `keys[].key` MUST duy nhất, khuyến nghị `snake_case`.
- `keys[].image_label` MUST không rỗng.
- `keys[].input.selector` hoặc `xpath` MUST có ít nhất 1 giá trị trước khi autofill.
- `target.submit.selector` hoặc `target.submit.xpath` MUST có ít nhất 1 giá trị trước khi submit/auto-submit.
- `runtime.max_image_side_px` SHOULD nằm trong khoảng 1000–2000.
- `handwriting.provider_order` MUST chỉ chứa `ollama`/`gemini` đã hỗ trợ.
- `handwriting.gemini.image_scope` MUST là `name_crop` (không gửi full form lên cloud).
- `handwriting.gemini.enabled=true` MUST có API key (UI hoặc `GEMINI_API_KEY`).
- `handwriting.ollama` MUST có `base_url` và `model` khi bật.

#### Field MVP mặc định
- `ho_ten` (Họ tên) — bắt buộc.
- `so_dien_thoai` (Số điện thoại) — bắt buộc, hậu xử lý nên gồm `digits_only`.

### 7.2 Kết quả parse (`result.json`)

MVP lưu **1 file tổng** cho toàn job (dễ triển khai/debug). Có thể mở rộng sang lưu từng ảnh sau.

```json
{
  "job_id": "job_20261205_100000",
  "created_at": "2026-12-05T10:00:00Z",
  "source_dir": "/path/to/images",
  "config_version": 1,
  "summary": {
    "total": 2,
    "parsed": 1,
    "error": 0
  },
  "items": [
    {
      "id": "img_0001",
      "file_name": "sv001.jpg",
      "file_path": "/path/to/images/sv001.jpg",
      "status": "parsed",
      "confidence": 0.93,
      "fields": {
        "ho_ten": "Nguyen Van A",
        "so_dien_thoai": "0912345678"
      },
      "field_meta": {
        "ho_ten": {
          "confidence": 0.95,
          "source_label": "Họ và tên",
          "raw_text": "Nguyen Van A",
          "needs_review": false
        },
        "so_dien_thoai": {
          "confidence": 0.91,
          "source_label": "Số điện thoại",
          "raw_text": "0912 345 678",
          "needs_review": false
        }
      },
      "error": null
    }
  ]
}
```

### 7.3 Trạng thái runtime (`status.json` hoặc in-memory state)

MVP nên ghi `status.json` để GUI dễ poll/khôi phục trạng thái.

```json
{
  "job_id": "job_20261205_100000",
  "state": "running",
  "total": 10,
  "processed": 3,
  "current_index": 3,
  "current_file": "sv004.jpg",
  "current_image_path": "/path/to/images/sv004.jpg",
  "current_item_status": "filled_waiting_review",
  "message": "Đang chờ duyệt",
  "updated_at": "2026-12-05T10:05:10Z"
}
```

### 7.4 Trạng thái bản ghi (item status)
`pending` → `parsing` → `parsed` → `filling` → `filled_waiting_review` → `submitted`  
Nhánh khác: `skipped`, `error`.

- `filled_waiting_review` chỉ dùng khi `auto_submit=false`.
- Khi `auto_submit=true`, có thể chuyển `filling` → `submitted` (bỏ qua chờ duyệt).

---

## 8. Quyết định & Ràng buộc

### 8.1 Ràng buộc đã chốt
- Không dùng extension trình duyệt.
- Không bắt buộc dùng JavaScript source trong dự án (ưu tiên Python).
- Chạy được trên Linux và Windows.
- Parser phải ưu tiên **độ chính xác** hơn tốc độ.
- Parser mặc định local; mục tiêu RAM khi parse **< ~2 GB** trên máy 3 GB.
- Họ tên: Gemini cloud đọc **crop họ tên** (chỉ dùng free tier) và là nguồn duy nhất được auto-submit khi confidence đạt; Ollama local là fallback offline luôn cần duyệt tay.
- SĐT: RapidOCR local là nguồn chính; provider chỉ bổ sung khi local không hợp lệ.
- Provider phải thay thế được qua config, không hard-code model/prompt.
- Ảnh đầu vào: ảnh chụp giấy tờ có chữ in và chữ viết tay.
- MVP chỉ xử lý **1 form web đích** và dùng **1 profile mặc định** (`default`).
- Submit button selector được cấu hình trên UI (không hardcode).
- Field MVP: `ho_ten`, `so_dien_thoai`.
- Ảnh mẫu thực tế cùng mẫu biểu mẫu.
- Output MVP: `result.json` (tổng) + `status.json`.

### 8.2 Quyết định kỹ thuật liên quan
- **Playwright cho autofill web**: thao tác DOM ổn định, chạy nền được, không chiếm chuột.
- **OpenCV cho parser**: tiền xử lý ảnh (deskew/denoise/threshold/crop), không dùng để điều khiển web.
- **RapidOCR cho OCR MVP**: nhẹ hơn stack nặng, phù hợp CPU-only và giới hạn RAM.
- **Ollama + glm-ocr q8_0 cho handwriting local**: free/offline; phải unload trước Chromium.
- **Gemini free tier cho họ tên**: chỉ crop tên, có quota/cache/backoff, là nguồn duy nhất được auto-submit.
- **Ollama + glm-ocr là fallback offline**: không gửi dữ liệu ra ngoài nhưng tên luôn cần duyệt.
- **Xử lý tuần tự**: giảm RAM và dễ đối soát.

### 8.2.1 Chiến lược RAM 3GB
1. RapidOCR đọc SĐT + tạo crop họ tên.
2. `release()` OCR.
3. Gọi Ollama full-form (hoặc Gemini crop nếu Ollama lỗi/không đạt).
4. Unload Ollama (`keep_alive=0`) + `gc.collect()` (chỉ khi Ollama fallback được dùng).
5. Mở Chromium để điền/submit.
6. Đóng browser trước batch kế tiếp; OCR được nạp lại lazy.

### 8.3 Rủi ro & hướng giảm thiểu
| Rủi ro | Ảnh hưởng | Giảm thiểu |
|---|---|---|
| Chữ viết tay khó đọc | Sai dữ liệu | OCR theo vùng + confidence + bước duyệt thủ công |
| Ảnh chụp mờ/nghiêng | OCR kém | Preprocess OpenCV, cảnh báo chất lượng ảnh |
| Selector web thay đổi | Autofill fail | Lưu selector + xpath fallback + picker cấu hình lại |
| Thiếu runtime (Tesseract/Playwright browser) khi đóng gói | App không chạy | Kiểm tra môi trường lúc khởi động, hướng dẫn cài đặt rõ |
| Vượt RAM 3GB | Crash/treo | 1 ảnh/lần, resize ảnh, release OCR + unload Ollama trước Chromium |
| Ollama chưa cài/model thiếu | Không có tên | `test_connection()` báo lỗi rõ; fallback Gemini/review tay |
| Free tier Gemini đổi quota | Hết request | Cache hash, giới hạn ngày, không tự trả phí |

---

## 9. Yêu cầu đóng gói & triển khai

### 9.1 Chạy phát triển (dev)
- Python 3.10+.
- Cài dependencies qua `pyproject.toml`.
- Cài browser cho Playwright (`playwright install chromium`) khi dùng autofill web.
- Parser chạy local, không cần internet.

### 9.2 Đóng gói (MVP)
- Dùng **PyInstaller**.
- Build riêng cho từng OS:
  - Windows: build trên Windows.
  - Linux: build trên Linux.
- Khuyến nghị bản phân phối dạng **thư mục portable** (dễ kèm runtime/deps) trước, sau đó mới cân nhắc one-file.
- Khi đóng gói kèm Ollama: dùng **onedir + installer**, kèm Ollama runtime CPU-only, model blobs `glm-ocr:q8_0`, prompt/config mặc định và LICENSE/NOTICE.
- Không dùng one-file cho bản kèm model vì ~1.8GB sẽ giải nén vào temp mỗi lần chạy.
- Bố cục bundle offline:
  ```text
  OCR-Autofill/
    OCR-Autofill(.exe)
    ollama/ollama(.exe)
    ollama/models/              # blobs đã pull
    playwright-browsers/        # Chromium offline
    configs/, output/, .browser_profile/   # tạo khi chạy
  run.sh | run.bat
  install.sh                    # Linux; Windows dùng installer.iss
  ```
- Script đóng gói: `scripts/build_offline_bundle.py` (copy app/ollama/models/Chromium, tạo launcher + archive). Windows: `packaging/windows/installer.iss` với Inno Setup.
- Set `OLLAMA_MODELS`, `OLLAMA_HOST` (cổng riêng), `OLLAMA_KEEP_ALIVE=0`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`; app tự start/stop sidecar khi phát hiện binary bundled (`parser/handwriting/sidecar.py`).
- Playwright được trỏ vào `playwright-browsers/` bundled qua `configure_bundled_playwright()`; biến môi trường `PLAYWRIGHT_BROWSERS_PATH` vẫn được ưu tiên.

### 9.3 Runtime dependencies cần kiểm tra khi khởi động
- Python runtime (đã đóng gói).
- Playwright Chromium (cho autofill).
- RapidOCR/ONNXRuntime dependencies.
- Quyền đọc folder ảnh / ghi folder output & config.

### 9.4 Cấu hình máy tối thiểu cho parser (khuyến nghị vận hành)
- CPU: 2 cores (x64)
- RAM hệ thống: 3GB (tối thiểu khi dùng Ollama q8 + Chromium lần lượt), 8GB khuyến nghị
- RAM mục tiêu cho process: < ~2GB, đỉnh < 2.4GB
- Ổ cứng trống: >= 5GB (thêm ~3GB nếu đóng gói Ollama + model offline)
- GPU: không cần
- OS: Linux/Windows

---

## 10. Logging, lỗi & khả năng quan sát

### 10.1 Logging
- MUST log theo `job_id`, `file_name`, `key` (khi có).
- Log tối thiểu: bắt đầu/kết thúc job, parse từng ảnh, lỗi OCR, lỗi selector, submit kết quả.
- Lưu log local (file) + hiển thị tóm tắt trên GUI.

### 10.2 Xử lý lỗi
- Lỗi 1 ảnh: đánh `error`, lưu message, tiếp tục ảnh sau.
- Lỗi input mapping: báo key bị lỗi, không submit nếu field bắt buộc thiếu.
- Lỗi submit: giữ trạng thái chờ duyệt để người dùng thử lại.

---

## 11. Kế hoạch kiểm thử & tiêu chí nghiệm thu

### 11.1 Test cases tối thiểu
- Parser đọc đúng danh sách ảnh từ folder.
- Parser xuất JSON đúng schema với trường hợp thành công/thất bại.
- OCR trên ảnh mẫu chữ in: trích xuất đúng các field cấu hình.
- Ảnh có chữ viết tay: hệ thống vẫn trả kết quả/đánh dấu cần review, không crash.
- SĐT local đúng 4/4 trên bộ ảnh `sandbox/batch4`.
- Provider handwriting high-confidence auto-accept; confidence thấp → review.
- Fallback Ollama lỗi/không trả tên → Gemini crop; Gemini confidence thấp → review, không auto-submit.
- Cache/quota/JSON fence/backoff của handwriting service.
- GUI chọn folder và hiển thị tiến trình `x/y`.
- GUI hiển thị ảnh đang xử lý.
- Lưu được key mapping (selector/xpath + image_label).
- Autofill điền đúng giá trị vào form.
- Auto Submit ON: tự submit.
- Auto Submit OFF: hiện Duyệt/Từ chối; Duyệt submit, Từ chối bỏ qua và chuyển bản tiếp theo.

### 11.2 Acceptance Criteria (nghiệm thu MVP)
1. Chạy được app trên Linux và Windows (bản build tương ứng từng OS).
2. Chọn folder ảnh và parse tuần tự ra JSON.
3. Hiển thị tiến trình và ảnh đang xử lý trên GUI.
4. Tạo được key mapping và dùng lại được cho lần chạy sau.
5. Autofill điền đúng form theo mapping.
6. Auto Submit ON/OFF hoạt động đúng như mô tả.
7. Parser xử lý 1 ảnh/lần và giữ process < ~2 GB trên máy 3 GB (cần xác nhận bằng đo thực tế với Ollama).
8. Lỗi một ảnh hoặc một provider không làm dừng toàn bộ job.
9. SĐT local đúng 4/4 ảnh mẫu; họ tên có provider đạt ngưỡng được auto-accept, không đạt thì review.

---

## 12. Lộ trình triển khai đề xuất

### Phase 1 — Nền tảng
- Tạo cấu trúc repo, `shared/models`, schema config/result/status.
- Parser CLI/service đọc folder + preprocess + RapidOCR.

### Phase 2 — Autofill core
- Playwright service mở trang, fill form theo selector/xpath.
- Cơ chế picker chọn ô input và lưu mapping.

### Phase 3 — GUI tích hợp
- Màn hình chính: folder, progress, preview ảnh, toggle auto-submit, duyệt/từ chối.
- Kết nối parser + autofill + trạng thái runtime.

### Phase 4 — Đóng gói & ổn định
- Kiểm tra môi trường, logging, xử lý lỗi.
- Build PyInstaller Linux/Windows, viết README hướng dẫn chạy.

---

## 13. Backlog mở rộng (sau MVP)
- Template theo loại biểu mẫu (profile/form template).
- Crop vùng cố định theo mẫu để tăng độ chính xác chữ viết tay.
- Export báo cáo CSV/Excel.
- Hỗ trợ nhiều ngôn ngữ OCR cấu hình trong UI.
- Chế độ batch review (duyệt hàng loạt).
- Kiểm thử tự động end-to-end cho flow autofill.

---

## 14. Quyết định đã chốt (Q&A)
1. **Trang web đích là cố định 1 form hay nhiều form (cần nhiều profile)?**  
   - Chốt: **1 form**.  
   - Ghi chú: "profile" là một bộ cấu hình riêng cho từng form/ngữ cảnh (URL, keys, submit selector, rule parse). MVP chỉ cần **1 profile mặc định** (`default`), nhưng vẫn giữ field `profile_name` để mở rộng sau.

2. **Cách submit chuẩn là click nút nào (selector nút submit có cố định không)?**  
   - Chốt: **Cho cấu hình selector nút submit trên UI**.  
   - Lưu `target.submit.selector` (ưu tiên) + `target.submit.xpath` (fallback).

3. **Danh sách field MVP ban đầu gồm những key nào?**  
   - Chốt: **Họ tên và Số điện thoại**.  
   - Key đề xuất: `ho_ten`, `so_dien_thoai` (cả hai `required=true`).

4. **Ảnh mẫu thực tế có định dạng giống nhau hay nhiều mẫu khác nhau?**  
   - Chốt: **Cùng mẫu biểu mẫu**.

5. **Có cần lưu output JSON theo từng ảnh riêng biệt hay chỉ 1 file tổng?**  
   - Chốt: **Cái nào dễ thì làm**.  
   - MVP chọn: **1 file tổng `result.json` + `status.json`** (dễ triển khai và debug).
