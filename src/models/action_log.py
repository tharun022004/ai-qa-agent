from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.ir import ContextHop, validate_context_chain_locators


class LocatorMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["xpath", "css", "id", "name"] = "xpath"
    value: str = Field(min_length=1)
    stability_score: Literal["HIGH", "MEDIUM", "LOW"]
    rule_tier: int = Field(ge=1, le=8)


class VerifiedActionStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: int = Field(ge=1)
    snapshot_id: str = Field(min_length=1)
    page_url: str = Field(min_length=1)
    action: Literal["click", "fill", "select"]
    locator: LocatorMetadata
    execution_status: Literal["success", "failure", "skipped"]
    verification_status: Literal["passed", "failed", "not_checked"]
    retry_count: int = Field(default=0, ge=0)
    timestamp: datetime
    error_category: str | None = None
    error_reason: str | None = None
    value_ref: str | None = None
    value: str | None = None
    reconciliation_outcome: Literal[
        "CONFIRMED_COMPLETED",
        "CONFIRMED_NOT_EXECUTED",
        "UNKNOWN",
    ] | None = None
    context_chain: list[ContextHop] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_context_chain(self) -> "VerifiedActionStep":
        validate_context_chain_locators(self.context_chain, self.locator.type)
        return self


class AssertionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: int = Field(ge=1)
    cmd: Literal[
        "assert_visible",
        "assert_text",
        "assert_url",
        "assert_attribute",
        "assert_count",
        "assert_value",
    ]
    operator: Literal["equals", "contains", "gte", "lte", "regex", "not_visible"]
    expected: str | int | float
    actual: str | int | float | None = None
    passed: bool
    locator_ref: str | None = None
    locator: LocatorMetadata | None = None
    page_url: str | None = None
    attribute: str | None = None
    error_reason: str | None = None
    context_chain: list[ContextHop] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_context_chain(self) -> "AssertionRecord":
        target_type = self.locator.type if self.locator is not None else None
        validate_context_chain_locators(self.context_chain, target_type)
        return self


class ModelTransitionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn: int = Field(default=1, ge=1)
    from_model: str = Field(min_length=1)
    to_model: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    http_status: int | None = None
    retry_count: int = Field(default=0, ge=0)
    timestamp: datetime


class ApprovalRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(min_length=1)
    action_hash: str = Field(min_length=1)
    approver_id: str = Field(min_length=1)
    timestamp: datetime
    decision: Literal["approved", "rejected"]
    operation: str = ""
    risk_tier: str = ""
    target_label: str = ""


class TokenTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    retry_tokens: int = Field(default=0, ge=0)


class VisualRedactionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn: int = Field(default=1, ge=1)
    trigger_reason: str = Field(min_length=1)
    outcome: Literal[
        "redacted_and_sent",
        "blocked_fail_closed",
        "no_vision_client",
        "budget_exhausted",
    ]
    blocked_reason: str | None = None
    masked_region_count: int = Field(default=0, ge=0)
    timestamp: datetime


class WorkflowExecutionLog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_id: str = Field(min_length=1)
    test_name: str = Field(min_length=1)
    status: Literal["RUNNING", "COMPLETE", "FAIL", "NEED_HUMAN"]
    start_url: str | None = None
    steps: list[VerifiedActionStep] = Field(default_factory=list)
    assertions: list[AssertionRecord] = Field(default_factory=list)
    token_telemetry: TokenTelemetry = Field(default_factory=TokenTelemetry)
    model_transitions: list[ModelTransitionRecord] = Field(default_factory=list)
    approvals: list[ApprovalRecord] = Field(default_factory=list)
    visual_fallback_invocations: int = Field(default=0, ge=0)
    visual_trigger_reasons: list[str] = Field(default_factory=list)
    visual_redaction_outcomes: list[VisualRedactionRecord] = Field(default_factory=list)
    workflow_id: str | None = None
