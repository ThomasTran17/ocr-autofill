"""High-level autofill service on top of BrowserSession."""

from __future__ import annotations

from typing import Any

from autofill.browser import BrowserSession
from autofill.selectors import fill_fields, submit_form
from shared.models import KeyConfig, SubmitTarget


class AutofillService:
    def __init__(self, session: BrowserSession) -> None:
        self.session = session

    def open(self, url: str) -> None:
        self.session.goto(url)

    def fill(
        self, values: dict[str, Any], keys: list[KeyConfig], *, fill_empty: bool = False
    ) -> tuple[int, list[str]]:
        return fill_fields(self.session.page, values, keys, fill_empty=fill_empty)

    @staticmethod
    def missing_required(values: dict[str, Any], keys: list[KeyConfig]) -> list[str]:
        return [
            key.key
            for key in keys
            if key.enabled and key.required and not str(values.get(key.key) or "").strip()
        ]

    def submit(self, target: SubmitTarget) -> tuple[bool, str]:
        return submit_form(self.session.page, target)
