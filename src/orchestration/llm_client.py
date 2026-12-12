from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol
from urllib.request import Request, urlopen

from pydantic import ValidationError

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
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    async def propose(self, prompt: str) -> LLMResult:
        payload = json.dumps({
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Return only JSON matching the strict AI QA LLMResponse contract. "
                        "Never include thought, idempotent, COMPLETE, DONE, XPath, HTML, "
                        "or raw secret templates."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "temperature": 0,
        }).encode("utf-8")
        request = Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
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
            raise ValueError("LLM returned an invalid strict response") from exc
        usage = body.get("usage", {})
        return LLMResult(
            response=llm_response,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
        )
