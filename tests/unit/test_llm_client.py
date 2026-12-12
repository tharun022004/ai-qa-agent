import json

import pytest

from src.execution.policy_engine import SecretRedactor
from src.models.llm_contract import LLMResponse
from src.orchestration.llm_client import OpenAICompatibleLLMClient


class FakeHTTPResponse:
    def __init__(self, body: dict[str, object]) -> None:
        self.body = body

    def __enter__(self) -> "FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.body).encode("utf-8")


@pytest.mark.asyncio
async def test_openai_request_uses_json_schema_format_and_user_agent(monkeypatch):
    response_body = {
        "choices": [{
            "message": {
                "content": json.dumps({
                    "snapshot_id": "page_001",
                    "proposed_status": "CONTINUE",
                    "actions": [],
                    "assertions": [],
                }),
            },
        }],
        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
    }
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeHTTPResponse(response_body)

    monkeypatch.setattr("src.orchestration.llm_client.urlopen", fake_urlopen)
    client = OpenAICompatibleLLMClient(
        base_url="https://api.example.test/v1",
        model="qa-model",
        api_key="test-key",
    )

    result = await client.propose("Inspect the current page.")

    request = captured["request"]
    payload = json.loads(request.data.decode("utf-8"))
    system_prompt = payload["messages"][0]["content"]
    compact_schema = json.dumps(
        LLMResponse.model_json_schema(),
        separators=(",", ":"),
    )

    assert request.get_header("User-agent") == "ai-qa-agent/1.0"
    assert request.get_header("Accept") == "application/json"
    assert payload["response_format"] == {"type": "json_object"}
    assert compact_schema in system_prompt
    assert "single JSON object" in system_prompt
    assert "no extra keys" in system_prompt
    assert "no Markdown fences" in system_prompt
    assert result.response.proposed_status == "CONTINUE"
    assert result.input_tokens == 4
    assert result.output_tokens == 2


@pytest.mark.asyncio
async def test_validation_error_details_are_included_without_secret_values(monkeypatch):
    secret = "response-secret-value"
    response_body = {
        "choices": [{
            "message": {
                "content": json.dumps({
                    "snapshot_id": "page_001",
                    "proposed_status": "COMPLETE",
                    "actions": [],
                    "assertions": [],
                    "extra_field": secret,
                }),
            },
        }],
    }
    monkeypatch.setattr(
        "src.orchestration.llm_client.urlopen",
        lambda request, timeout: FakeHTTPResponse(response_body),
    )
    client = OpenAICompatibleLLMClient(redactor=SecretRedactor([secret]))

    with pytest.raises(ValueError) as error:
        await client.propose("Inspect the current page.")

    message = str(error.value)
    assert "proposed_status" in message
    assert "extra_forbidden" in message
    assert secret not in message
    assert error.value.__suppress_context__
