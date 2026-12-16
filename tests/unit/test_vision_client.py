from __future__ import annotations

import base64
import io
import json
from urllib.error import HTTPError, URLError

import pytest
from pydantic import ValidationError

from src.execution.policy_engine import SecretRedactor
from src.orchestration.vision_client import (
    OpenAICompatibleVisionClient,
    VisualFallbackHint,
)


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_openai_compatible_vision_client_framing_and_usage(monkeypatch):
    captured: dict = {}

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return _FakeHTTPResponse({
            "choices": [
                {
                    "message": {
                        "content": json.dumps({
                            "target_description": "Signature pad canvas",
                            "matched_label": "Sign here",
                            "suggested_element_id": 2,
                            "control_type": "canvas",
                            "approximate_box": {"x": 10.0, "y": 20.0, "width": 100.0, "height": 40.0},
                            "confidence": "HIGH",
                            "blocking_issue": None,
                        })
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 35},
        })

    monkeypatch.setattr("src.orchestration.vision_client.urlopen", fake_urlopen)
    client = OpenAICompatibleVisionClient(
        base_url="http://localhost:11434/v1/",
        model="llava-test",
        api_key="vis-secret-key-999",
        timeout_seconds=12.0,
    )
    png_bytes = b"\x89PNG\r\n\x1a\nfake-redacted-bytes"

    res = await client.analyze(
        png_bytes,
        goal="Sign the canvas",
        page_url="https://staging.example.com/sign",
        trigger_reason="canvas_or_image_control_detected",
    )

    assert captured["url"] == "http://localhost:11434/v1/chat/completions"
    assert captured["timeout"] == 12.0
    assert captured["headers"]["Authorization"] == "Bearer vis-secret-key-999"
    req_body = captured["body"]
    assert req_body["model"] == "llava-test"
    assert req_body["response_format"] == {"type": "json_object"}
    assert req_body["temperature"] == 0
    assert req_body["max_tokens"] == 512
    sys_msg = req_body["messages"][0]["content"]
    assert "strictly read-only visual UI assistant" in sys_msg
    assert "untrusted webpage content" in sys_msg
    user_parts = req_body["messages"][1]["content"]
    assert "TRUSTED_GOAL: Sign the canvas" in user_parts[0]["text"]
    assert "UNTRUSTED_PAGE_URL: https://staging.example.com/sign" in user_parts[0]["text"]
    assert "TRIGGER_REASON: canvas_or_image_control_detected" in user_parts[0]["text"]
    expected_b64 = base64.b64encode(png_bytes).decode("ascii")
    assert user_parts[1]["image_url"]["url"] == f"data:image/png;base64,{expected_b64}"

    assert res.hint.control_type == "canvas"
    assert res.hint.confidence == "HIGH"
    assert res.input_tokens == 120
    assert res.output_tokens == 35
    assert res.model == "llava-test"


@pytest.mark.asyncio
async def test_openai_compatible_vision_client_usage_none_and_fallback(monkeypatch):
    responses = [
        {
            "choices": [{"message": {"content": json.dumps({"target_description": "Chart region"})}}],
            "usage": None,
        },
        {
            "choices": [{"message": {"content": json.dumps({"target_description": "Chart region"})}}],
            "usage": {"input_tokens": 11, "output_tokens": 7},
        },
    ]

    def fake_urlopen(request, timeout=0):
        return _FakeHTTPResponse(responses.pop(0))

    monkeypatch.setattr("src.orchestration.vision_client.urlopen", fake_urlopen)
    client = OpenAICompatibleVisionClient()

    res_none = await client.analyze(
        b"\x89PNG\r\n\x1a\n",
        goal="Inspect chart",
        page_url="https://staging.example.com",
        trigger_reason="canvas_or_image_control_detected",
    )
    assert res_none.input_tokens == 0
    assert res_none.output_tokens == 0

    res_fallback = await client.analyze(
        b"\x89PNG\r\n\x1a\n",
        goal="Inspect chart",
        page_url="https://staging.example.com",
        trigger_reason="canvas_or_image_control_detected",
    )
    assert res_fallback.input_tokens == 11
    assert res_fallback.output_tokens == 7


@pytest.mark.asyncio
async def test_openai_compatible_vision_client_redacts_secrets_on_http_and_url_errors(monkeypatch):
    secret_redactor = SecretRedactor(["EXTRA_SECRET_XYZ"])
    client = OpenAICompatibleVisionClient(
        api_key="VISION_API_KEY_SECRET_123",
        redactor=secret_redactor,
    )

    def raise_http_error(request, timeout=0):
        raise HTTPError(
            url=request.full_url,
            code=401,
            msg="Unauthorized VISION_API_KEY_SECRET_123",
            hdrs={},
            fp=io.BytesIO(b""),
        )

    monkeypatch.setattr("src.orchestration.vision_client.urlopen", raise_http_error)
    with pytest.raises(RuntimeError) as http_exc:
        await client.analyze(
            b"\x89PNG\r\n\x1a\n",
            goal="Sign",
            page_url="https://staging.example.com",
            trigger_reason="canvas_or_image_control_detected",
        )
    assert "VISION_API_KEY_SECRET_123" not in str(http_exc.value)
    assert "HTTP 401" in str(http_exc.value)

    def raise_url_error(request, timeout=0):
        raise URLError("Connection failed with key VISION_API_KEY_SECRET_123 token=EXTRA_SECRET_XYZ")

    monkeypatch.setattr("src.orchestration.vision_client.urlopen", raise_url_error)
    with pytest.raises(RuntimeError) as url_exc:
        await client.analyze(
            b"\x89PNG\r\n\x1a\n",
            goal="Sign",
            page_url="https://staging.example.com",
            trigger_reason="canvas_or_image_control_detected",
        )
    assert "VISION_API_KEY_SECRET_123" not in str(url_exc.value)
    assert "EXTRA_SECRET_XYZ" not in str(url_exc.value)
    assert "[REDACTED]" in str(url_exc.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"target_description": "ok", "unexpected": "bad"},
        {"target_description": "<html onload='alert(1)'>"},
        {"target_description": "Click //@data-testid"},
        {"target_description": "Use normalize-space(.)='Login'"},
        {"target_description": "Inject ${API_KEY}"},
        {"target_description": "Inject {{SECRET}}"},
    ],
)
def test_visual_fallback_hint_rejects_unsafe_or_extra_fields(payload):
    with pytest.raises(ValidationError):
        VisualFallbackHint.model_validate(payload)
