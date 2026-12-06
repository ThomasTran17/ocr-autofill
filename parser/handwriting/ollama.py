"""Local Ollama provider with an HTTP fallback (no hard dependency)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from parser.handwriting.base import (
    FormExtraction,
    HandwritingError,
    extraction_from_row,
    image_b64,
    parse_json_payload,
    rows_from_payload,
)

try:  # Optional dependency: the app still works through raw HTTP.
    import ollama as _ollama  # type: ignore
except Exception:  # noqa: BLE001 - package missing/broken must not break startup
    _ollama = None


def _request_json(
    url: str,
    payload: dict | None = None,
    timeout: int = 120,
    method: str | None = None,
) -> dict:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method or ("POST" if data else "GET"),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise HandwritingError(f"Ollama HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise HandwritingError(
            "Không kết nối được Ollama. Hãy chạy 'ollama serve' hoặc kiểm tra "
            f"base_url. Chi tiết: {exc.reason}"
        ) from exc


def _response_text(response) -> str:
    """Normalise ollama-python objects, dicts and raw strings."""

    if response is None:
        return ""
    message = getattr(response, "message", None)
    if message is not None:
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")
        if content is not None:
            return str(content)
    if isinstance(response, dict):
        message = response.get("message") or {}
        if isinstance(message, dict) and message.get("content") is not None:
            return str(message["content"])
        if response.get("response") is not None:
            return str(response["response"])
    return str(response)


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        image_scope: str = "full_form",
        batch_size: int = 1,
        timeout: int = 120,
        keep_alive: str = "5m",
        num_ctx: int = 4096,
        transport=None,
    ) -> None:
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self.model = (model or "").strip()
        self.image_scope = image_scope
        self.batch_size = max(1, batch_size)
        self.timeout = timeout
        self.keep_alive = keep_alive
        self.num_ctx = num_ctx
        self._transport = transport

    # ------------------------------------------------------------------ http
    def _chat_via_package(self, messages: list[dict]) -> str:
        client = _ollama.Client(host=self.base_url, timeout=self.timeout)
        response = client.chat(
            model=self.model,
            messages=messages,
            format="json",
            options={"temperature": 0, "num_ctx": self.num_ctx},
            keep_alive=self.keep_alive,
        )
        return _response_text(response)

    def _chat_via_http(self, messages: list[dict]) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_ctx": self.num_ctx},
        }
        if self._transport is not None:
            response = self._transport(
                f"{self.base_url}/api/chat", payload, self.timeout
            )
        else:
            response = _request_json(
                f"{self.base_url}/api/chat", payload, self.timeout
            )
        return _response_text(response)

    def _chat(self, messages: list[dict]) -> str:
        if _ollama is not None:
            try:
                return self._chat_via_package(messages)
            except HandwritingError:
                raise
            except Exception:  # noqa: BLE001 - fall back to raw HTTP
                pass
        return self._chat_via_http(messages)

    # --------------------------------------------------------------- public
    def extract(self, images: list[bytes], prompt: str) -> list[FormExtraction]:
        messages = [
            {
                "role": "user",
                "content": prompt,
                "images": [image_b64(image) for image in images],
            }
        ]
        text = self._chat(messages)
        rows = rows_from_payload(parse_json_payload(text))

        results = [
            FormExtraction(provider=self.name, model=self.model) for _ in images
        ]
        for position, row in enumerate(rows):
            index, extraction = extraction_from_row(
                row, self.name, self.model, fallback_index=position
            )
            if 0 <= index < len(results):
                results[index] = extraction
        return results

    def test_connection(self) -> str:
        version = _request_json(f"{self.base_url}/api/version", timeout=self.timeout)
        tags = _request_json(f"{self.base_url}/api/tags", timeout=self.timeout)
        names = [
            str(item.get("name") or item.get("model") or "")
            for item in tags.get("models") or []
        ]
        target = self.model
        found = any(
            name == target
            or name.split(":")[0] == target.split(":")[0]
            or name.startswith(target)
            for name in names
        )
        if not found:
            raise HandwritingError(
                f"Ollama đang chạy nhưng chưa có model '{target}'. "
                f"Chạy: ollama pull {target}"
            )
        return f"Ollama {version.get('version', '?')} — model {target} sẵn sàng."

    def release(self) -> None:
        """Unload the model so Chromium can use the RAM."""

        payload = {"model": self.model, "keep_alive": 0}
        try:
            if self._transport is not None:
                self._transport(
                    f"{self.base_url}/api/generate", payload, 10
                )
            else:
                _request_json(
                    f"{self.base_url}/api/generate",
                    payload,
                    timeout=10,
                )
        except Exception:  # noqa: BLE001 - best effort only
            pass
