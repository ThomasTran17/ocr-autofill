from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_builds_with_three_tabs(qapp):
    from app.ui.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.tabs.count() == 3
        assert window.tabs.tabText(0) == "Chạy"
        assert window.tabs.tabText(1) == "Cấu hình"
        assert window.tabs.tabText(2) == "Môi trường"
        assert window.environment_tab.table.rowCount() > 0
    finally:
        window.close()


def test_waiting_review_syncs_preview_with_item_file(qapp, tmp_path):
    from PySide6.QtGui import QColor, QImage

    from app.ui.main_window import MainWindow
    from shared.models import ItemResult

    img1 = tmp_path / "1.png"
    img4 = tmp_path / "4.png"
    for path, color in ((img1, QColor("red")), (img4, QColor("blue"))):
        image = QImage(32, 32, QImage.Format.Format_RGB32)
        image.fill(color)
        assert image.save(str(path))

    window = MainWindow()
    try:
        window._on_item_started(str(img4))
        assert window.preview_box.title().endswith("4.png")

        item1 = ItemResult(
            id="1",
            file_name="1.png",
            file_path=str(img1),
            fields={"ho_ten": "Nguyễn Hoàng Nam", "so_dien_thoai": "0384920175"},
        )
        window._on_waiting_review(item1)

        assert window.preview_box.title().endswith("1.png")
        assert window.pending_item is item1
        assert window.fields_table.item(0, 1).text() == "Nguyễn Hoàng Nam"
    finally:
        window.close()


def test_editing_field_during_review_requests_live_form_sync(qapp):
    import threading

    from app.services.config_store import default_config
    from app.services.job_runner import JobRunner
    from app.ui.main_window import MainWindow
    from shared.models import ItemResult

    class DummyRunner:
        def __init__(self):
            self.synced: list[dict[str, str]] = []

        def isRunning(self) -> bool:
            return False

        def request_form_sync(self, values: dict[str, str]) -> None:
            self.synced.append(dict(values))

    window = MainWindow()
    dummy = DummyRunner()
    window.runner = dummy  # type: ignore[assignment]
    try:
        item = ItemResult(
            id="1",
            file_name="1.png",
            fields={"ho_ten": "Nguyễn Hoàng Nam", "so_dien_thoai": "0384920175"},
        )
        window._on_waiting_review(item)
        # Populating the table must not trigger spurious form syncs.
        assert dummy.synced == []

        window.fields_table.item(0, 1).setText("Nguyễn Hoàng Nam (sửa)")
        assert len(dummy.synced) == 1
        assert dummy.synced[0]["ho_ten"] == "Nguyễn Hoàng Nam (sửa)"
        assert dummy.synced[0]["so_dien_thoai"] == "0384920175"
    finally:
        window.close()

    # Also verify JobRunner._wait_for_decision applies syncs before returning decision.
    class FakeAutofill:
        def __init__(self):
            self.calls: list[tuple[dict[str, str], bool]] = []

        def fill(self, values, _keys, *, fill_empty=False):
            self.calls.append((dict(values), fill_empty))
            return len(values), []

    runner = JobRunner(default_config())
    autofill = FakeAutofill()
    result_holder = []

    def worker():
        result_holder.append(runner._wait_for_decision(autofill))  # type: ignore[arg-type]

    t = threading.Thread(target=worker)
    t.start()
    runner.request_form_sync({"ho_ten": "Đã sửa", "so_dien_thoai": "0384920175"})
    # Wait briefly for sync to be processed, then approve.
    import time

    deadline = time.monotonic() + 2.0
    while not autofill.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    runner.resolve_decision(True, {"ho_ten": "Đã sửa"})
    t.join(timeout=2.0)

    assert autofill.calls == [
        ({"ho_ten": "Đã sửa", "so_dien_thoai": "0384920175"}, True)
    ]
    assert result_holder[0] is not None
    assert result_holder[0].approve is True
