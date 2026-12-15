from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.models.workflow import AllowedMutation


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunCreateRequest(StrictRequest):
    start_url: str = Field(min_length=1, max_length=2048)
    test_name: str = Field(default="", max_length=160)
    steps: list[str] = Field(min_length=1, max_length=100)
    expected_assertions: list[str] = Field(default_factory=list, max_length=100)
    extra_allowed_domains: list[str] | str | None = None
    allowed_mutations: list[AllowedMutation] = Field(default_factory=list)
    secrets: dict[str, str] = Field(default_factory=dict)
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "qwen/qwen3.8-27b"
    llm_fallback_models: list[str] = Field(
        default_factory=lambda: [
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
        ]
    )
    llm_api_key: str = ""
    headed_discovery: bool = False


class ReplayRequest(StrictRequest):
    visible_browser: bool = True
    execution_mode: Literal["local", "container"] = "local"
    developer_confirmed: bool = False
    secrets: dict[str, str] = Field(default_factory=dict)


class ApprovalDecisionRequest(StrictRequest):
    action_hash: str = Field(min_length=1, max_length=128)
    decision: Literal["approved", "rejected"]
    approver_id: str = Field(min_length=1, max_length=128)


class RunAccepted(BaseModel):
    run_id: str
    status: str


class ReplayAccepted(BaseModel):
    run_id: str
    replay_status: str

