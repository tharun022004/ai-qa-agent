from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol
from urllib.request import Request, urlopen

from pydantic import ValidationError

from src.execution.policy_engine import SecretRedactor
from src.models.llm_contract import LLMResponse


@dataclass(frozen=True)
class LLMResult:
    response: LLMResponse
    input_tokens: int = 0
    output_tokens: int = 0


class LLMClient(Protocol):
    async def propose(self, prompt: str) -> LLMResult: ...


class OpenAICompatibleLLMClient:
    def __init__(
        self,
        base_url: str = "http://localhost:11434/v1",
        model: str = "llama3",
        api_key: str = "ollama",
        timeout_seconds: float = 60.0,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.redactor = redactor or SecretRedactor()
        self.redactor.add(api_key)

    async def propose(self, prompt: str) -> LLMResult:
        schema = json.dumps(
            LLMResponse.model_json_schema(),
            separators=(",", ":"),
        )
        payload = json.dumps({
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Return a single JSON object matching this exact JSON Schema, "
                        "with no extra keys and no Markdown fences. Do not include thought "
                        "or idempotent fields, COMPLETE or DONE statuses, XPath, HTML, or "
                        f"raw secret templates. JSON Schema: {schema}"
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_object"},
            "stream": False,
            "temperature": 0,
        }).encode("utf-8")
        request = Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ai-qa-agent/1.0",
            },
            method="POST",
        )
        with urlopen(request, timeout=self.timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        try:
            llm_response = LLMResponse.model_validate(parsed)
        except ValidationError as exc:
            details = self.redactor.redact(exc.errors(include_input=False))
            detail_json = json.dumps(details, separators=(",", ":"), default=str)
            raise ValueError(
                f"LLM returned an invalid strict response: {detail_json}"
            ) from None
        usage = body.get("usage", {})
        return LLMResult(
            response=llm_response,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
        )
