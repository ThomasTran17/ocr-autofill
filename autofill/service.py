"""High-level autofill service on top of :class:`BrowserSession`."""

from __future__ import annotations

from typing import Any

from autofill.browser import BrowserSession, resolve_url
from autofill.selectors import fill_fields, submit_form
from shared.models import KeyConfig, SubmitTarget


class AutofillError(RuntimeError):
    pass


class AutofillService:
    def __init__(self, session: BrowserSession) -> None:
        self.session = session

    def open(self, url: str) -> None:
        self.session.goto(url)

    def fill(
        self,
        values: dict[str, Any],
        keys: list[KeyConfig],
        *,
        fill_empty: bool = False,
    ) -> tuple[int, list[str]]:
        return fill_fields(self.session.page, values, keys, fill_empty=fill_empty)

    @staticmethod
    def missing_required(values: dict[str, Any], keys: list[KeyConfig]) -> list[str]:
        missing: list[str] = []
        for key in keys:
            if not key.enabled or not key.required:
                continue
            value = values.get(key.key)
            if value is None or str(value).strip() == "":
                missing.append(key.key)
        return missing

    def submit(self, target: SubmitTarget) -> tuple[bool, str]:
        return submit_form(self.session.page, target)


def open_target_for_pick(url: str) -> str:
    """Return the resolved URL (kept as a small helper for the GUI)."""

    return resolve_url(url)
