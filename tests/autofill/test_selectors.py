from __future__ import annotations

from pathlib import Path

from autofill.browser import resolve_url
from autofill.selectors import _sandbox_record_count, fill_fields, submit_form
from shared.models import InputTarget, KeyConfig, SubmitTarget


class FakePage:
    def __init__(self, value):
        self.value = value

    def evaluate(self, script: str):
        return self.value


class BrokenPage:
    def evaluate(self, script: str):
        raise RuntimeError("page closed")


def test_resolve_url_keeps_web_urls():
    assert resolve_url("https://example.com/form") == "https://example.com/form"
    assert resolve_url("") == ""


def test_resolve_url_converts_local_file(tmp_path):
    path = tmp_path / "form.html"
    path.write_text("<html></html>", encoding="utf-8")
    assert resolve_url(str(path)).startswith("file://")
    assert resolve_url(str(path)).endswith("form.html")


def test_sandbox_record_count_handles_page_errors():
    assert _sandbox_record_count(FakePage(3)) == 3
    assert _sandbox_record_count(FakePage(None)) is None
    assert _sandbox_record_count(FakePage("4")) == 4
    assert _sandbox_record_count(BrokenPage()) is None


def test_fill_fields_retries_on_transient_dom_detachment():
    class FlakyLocator:
        def __init__(self, error_text: str):
            self.calls = 0
            self.error_text = error_text
            self.filled_with = None

        @property
        def first(self):
            return self

        def count(self):
            return 1

        def wait_for(self, state: str = "visible", timeout=5000):
            return None

        def scroll_into_view_if_needed(self, timeout=3000):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError(self.error_text)

        def fill(self, value: str, timeout=5000):
            self.filled_with = value

    class FlakyPage:
        def __init__(self):
            self.locators = {
                "#fullNameInput": FlakyLocator("Locator.scroll_into_view_if_needed: Element is not attached to the DOM"),
                "#phoneInput": FlakyLocator("Protocol error (DOM.scrollIntoViewIfNeeded): Cannot find context with specified id"),
            }
            self.load_waits = 0

        def locator(self, selector: str):
            return self.locators[selector]

        def wait_for_load_state(self, state: str, timeout=3000):
            self.load_waits += 1

        def wait_for_timeout(self, ms: int):
            return None

    page = FlakyPage()
    keys = [
        KeyConfig(key="ho_ten", input=InputTarget(selector="#fullNameInput")),
        KeyConfig(key="so_dien_thoai", input=InputTarget(selector="#phoneInput")),
    ]
    filled, errors = fill_fields(
        page,
        {"ho_ten": "Lê Minh Trí", "so_dien_thoai": "0912345678"},
        keys,
    )
    assert errors == []
    assert filled == 2
    assert page.load_waits == 2
    assert page.locators["#fullNameInput"].filled_with == "Lê Minh Trí"
    assert page.locators["#phoneInput"].filled_with == "0912345678"


def test_submit_form_waits_for_load_state():
    class SubmitLocator:
        @property
        def first(self):
            return self

        def count(self):
            return 1

        def wait_for(self, state: str = "visible", timeout=5000):
            return None

        def scroll_into_view_if_needed(self, timeout=3000):
            return None

        def click(self, timeout=5000):
            return None

    class SubmitPage:
        def __init__(self):
            self.counts = [0, 1]
            self.load_waits = 0

        def locator(self, _selector: str):
            return SubmitLocator()

        def evaluate(self, _script: str):
            return self.counts.pop(0)

        def wait_for_load_state(self, state: str, timeout=3000):
            self.load_waits += 1

        def wait_for_timeout(self, ms: int):
            return None

    page = SubmitPage()
    ok, msg = submit_form(page, SubmitTarget(selector="#submit"))
    assert ok is True
    assert "0 -> 1" in msg
    assert page.load_waits == 1


def test_fill_checkbox_radio_and_select_controls():
    class FakeOptionItem:
        def __init__(self, value: str, label: str = ""):
            self.value = value
            self.label = label or value
            self.checked = False

        @property
        def first(self):
            return self

        def wait_for(self, state: str = "visible", timeout=5000):
            return None

        def evaluate(self, script: str):
            return [self.value, self.label]

        def set_checked(self, state: bool, timeout=5000):
            self.checked = state

        def check(self, timeout=5000):
            self.checked = True

    class FakeGroupLocator:
        def __init__(self, items: list[FakeOptionItem]):
            self.items = items

        @property
        def first(self):
            return self.items[0]

        def count(self):
            return len(self.items)

        def nth(self, idx: int):
            return self.items[idx]

    class FakeSelectLocator:
        def __init__(self, options: list[dict[str, str]]):
            self.options = options
            self.selected_value = None

        @property
        def first(self):
            return self

        def wait_for(self, state: str = "visible", timeout=5000):
            return None

        def scroll_into_view_if_needed(self, timeout=3000):
            return None

        def evaluate(self, script: str):
            if "options" in script:
                return self.options
            return {"tag": "select", "type": ""}

        def select_option(self, value=None, label=None, index=None, timeout=5000):
            self.selected_value = value or label

    majors = FakeGroupLocator(
        [
            FakeOptionItem("Công nghệ ô tô"),
            FakeOptionItem("Kế toán doanh nghiệp"),
            FakeOptionItem("Quản trị khách sạn"),
        ]
    )
    majors.items[0].checked = True
    ranks = FakeGroupLocator(
        [
            FakeOptionItem("XS"),
            FakeOptionItem("Giỏi"),
            FakeOptionItem("Khá"),
        ]
    )
    select_loc = FakeSelectLocator(
        [{"value": "KHA", "label": "Khá"}, {"value": "GIOI", "label": "Giỏi"}]
    )

    class MultiPage:
        def __init__(self):
            self.map = {
                'input[name="majors"]': majors,
                'input[name="academicRank"]': ranks,
                "#rankSelect": select_loc,
            }

        def locator(self, selector: str):
            return self.map[selector]

    keys = [
        KeyConfig(
            key="nganh_quan_tam",
            input=InputTarget(selector='input[name="majors"]', input_type="checkbox"),
        ),
        KeyConfig(
            key="hoc_luc",
            input=InputTarget(selector='input[name="academicRank"]', input_type="radio"),
        ),
        KeyConfig(
            key="xep_loai",
            input=InputTarget(selector="#rankSelect", input_type="auto"),
        ),
    ]
    filled, errors = fill_fields(
        MultiPage(),
        {
            "nganh_quan_tam": "Kế toán, Quản trị khách sạn",
            "hoc_luc": "gioi",
            "xep_loai": "Khá",
        },
        keys,
    )
    assert errors == []
    assert filled == 3
    assert [i.checked for i in majors.items] == [False, True, True]
    assert [i.checked for i in ranks.items] == [False, True, False]
    assert select_loc.selected_value == "KHA"


def test_fill_file_input_waits_for_attached_and_sets_files():
    class FakeFileLocator:
        def __init__(self):
            self.wait_states: list[str] = []
            self.files: list[object] = []

        @property
        def first(self):
            return self

        def wait_for(self, state: str = "visible", timeout=5000):
            self.wait_states.append(state)

        def set_input_files(self, path, timeout=5000):
            self.files.append(path)

    class FilePage:
        def __init__(self):
            self.loc = FakeFileLocator()

        def locator(self, _selector: str):
            return self.loc

    page = FilePage()
    keys = [
        KeyConfig(
            key="anh_phieu",
            input=InputTarget(selector="#surveyImageInput", input_type="file"),
        )
    ]
    filled, errors = fill_fields(page, {"anh_phieu": "/tmp/sample.jpg"}, keys)
    assert errors == []
    assert filled == 1
    assert page.loc.wait_states == ["attached"]
    assert page.loc.files == ["/tmp/sample.jpg"]

    filled, errors = fill_fields(page, {"anh_phieu": ""}, keys, fill_empty=True)
    assert errors == []
    assert page.loc.files == ["/tmp/sample.jpg", []]


def test_fill_checkbox_resolves_value_aliases():
    from shared.models import ParseRule

    class FakeCheckbox:
        def __init__(self, value: str):
            self.value = value
            self.checked = False

        def evaluate(self, _script: str):
            return [self.value, self.value]

        def get_attribute(self, name: str):
            return self.value if name == "value" else None

        def set_checked(self, checked: bool, timeout=5000):
            self.checked = checked

    class FakeGroup:
        def __init__(self, items):
            self.items = items

        @property
        def first(self):
            return self.items[0]

        def count(self):
            return len(self.items)

        def nth(self, idx: int):
            return self.items[idx]

    class FakeItemProxy:
        def __init__(self, items):
            self._group = FakeGroup(items)

        @property
        def first(self):
            return self

        def wait_for(self, state: str = "visible", timeout=5000):
            return None

        def evaluate(self, script: str):
            if "tagName" in script:
                return {"tag": "input", "type": "checkbox"}
            return self._group.items[0].evaluate(script)

        def count(self):
            return self._group.count()

        def nth(self, idx: int):
            return self._group.nth(idx)

    items = [
        FakeCheckbox("Tiếng Anh"),
        FakeCheckbox("Truyền Thông Đa Phương Tiện"),
        FakeCheckbox("Marketing"),
    ]
    proxy = FakeItemProxy(items)

    class AliasPage:
        def locator(self, _selector: str):
            return proxy

    keys = [
        KeyConfig(
            key="nganh_quan_tam",
            input=InputTarget(selector='input[name="majors"]', input_type="checkbox"),
            parse=ParseRule(
                value_type="multi_choice",
                value_aliases={"Ngôn ngữ Anh": "Tiếng Anh"},
            ),
        )
    ]
    filled, errors = fill_fields(
        AliasPage(),
        {"nganh_quan_tam": "Ngôn ngữ Anh, Truyền thông đa phương tiện"},
        keys,
    )
    assert errors == []
    assert filled == 1
    assert [i.checked for i in items] == [True, True, False]
