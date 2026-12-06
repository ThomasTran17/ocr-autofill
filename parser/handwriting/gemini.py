"""Gemini free-tier provider (name crop only)."""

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

GEMINI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

Transport = object


def _urllib_transport(url: str, payload: dict, timeout: int) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise HandwritingError(f"Gemini HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise HandwritingError(f"Không kết nối được Gemini: {exc.reason}") from exc


def _extract_text(response: dict) -> str:
    candidates = response.get("candidates") or []
    if not candidates:
        feedback = response.get("promptFeedback") or {}
        raise HandwritingError(f"Gemini không trả kết quả: {feedback}")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    texts = [str(part.get("text", "")) for part in parts if part.get("text")]
    if not texts:
        raise HandwritingError("Gemini trả về nội dung rỗng.")
    return "".join(texts)


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        image_scope: str = "name_crop",
        batch_size: int = 10,
        timeout: int = 60,
        transport=None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "").strip()
        self.image_scope = image_scope
        self.batch_size = max(1, batch_size)
        self.timeout = timeout
        self._transport = transport or _urllib_transport

    def _url(self, model: str | None = None) -> str:
        return GEMINI_ENDPOINT.format(model=model or self.model) + f"?key={self.api_key}"

    def _payload(self, parts: list[dict]) -> dict:
        return {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "maxOutputTokens": 4096,
            },
        }

    def _generate(self, parts: list[dict], model: str | None = None) -> dict:
        if not self.api_key:
            raise HandwritingError("Chưa có Gemini API key.")
        return self._transport(self._url(model), self._payload(parts), self.timeout)

    def test_connection(self) -> str:
        response = self._generate([{"text": "Trả lời đúng một từ: OK"}])
        return _extract_text(response)[:120]

    def extract(self, images: list[bytes], prompt: str) -> list[FormExtraction]:
        parts: list[dict] = [{"text": prompt}]
        for index, image in enumerate(images):
            parts.append({"text": f"ẢNH {index}:"})
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": image_b64(image),
                    }
                }
            )
        response = self._generate(parts)
        rows = rows_from_payload(parse_json_payload(_extract_text(response)))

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

    def release(self) -> None:
        return None
