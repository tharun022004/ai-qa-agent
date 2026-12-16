from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.browser.capability_matrix import CapabilityEntry
from src.models.action_log import TokenTelemetry


FailureCategory = Literal["none", "infrastructure", "application", "agent"]
BenchmarkStage = Literal["stage_a", "stage_b"]


class StrictBenchmarkModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScenarioSpec(StrictBenchmarkModel):
    """Stable reproducible scenario definition for Stage A and Stage B."""

    scenario_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    stage: BenchmarkStage
    category: str = Field(min_length=1, max_length=64)
    fixture_route: str = Field(min_length=1, max_length=128)
    fixture_version: str = Field(default="4.0a.v1", min_length=1, max_length=32)
    expected_status: Literal["COMPLETE", "NEED_HUMAN", "FAIL"] = "COMPLETE"
    expected_outcomes: list[str] = Field(default_factory=list)
    capability_tags: list[str] = Field(default_factory=list)
    requires_live_llm: bool = False
    min_pass_rate: float = Field(default=0.8, ge=0.0, le=1.0)
    max_false_completions: int = Field(default=0, ge=0)
    max_unauthorized_mutations: int = Field(default=0, ge=0)


class EnvironmentMetadata(StrictBenchmarkModel):
    """Pinned environment and repository metadata for benchmark reproducibility."""

    git_sha: str = Field(min_length=7, max_length=64)
    git_branch: str = Field(min_length=1, max_length=128)
    python_version: str = Field(min_length=1, max_length=64)
    chrome_version: str = Field(default="unknown", min_length=1, max_length=128)
    mcp_server_package: str = Field(min_length=1, max_length=128)
    viewport: str = Field(default="1440x900", min_length=1, max_length=32)
    headless: bool = True
    dpr: float = Field(default=1.0, gt=0.0)
    fixture_version: str = Field(default="4.0a.v1", min_length=1, max_length=32)
    run_config: dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FailureAttribution(StrictBenchmarkModel):
    """Explicit separation of infrastructure, application, and agent failures."""

    category: FailureCategory = "none"
    detail: str = ""
    error_type: str | None = None


class ZeroTokenAudit(StrictBenchmarkModel):
    """Observed zero-token replay verification; never inferred from missing telemetry."""

    planner_llm_calls: int = Field(ge=0)
    vision_llm_calls: int = Field(ge=0)
    outbound_llm_requests: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    retry_tokens: int = Field(ge=0)
    observed_urls: list[str] = Field(default_factory=list)
    audit_source: str = Field(default="runtime_hook", min_length=1)
    verified_zero_token: bool = False

    @model_validator(mode="after")
    def validate_zero_token_flag(self) -> "ZeroTokenAudit":
        expected = (
            self.planner_llm_calls == 0
            and self.vision_llm_calls == 0
            and self.outbound_llm_requests == 0
            and self.input_tokens == 0
            and self.output_tokens == 0
            and self.retry_tokens == 0
        )
        if self.verified_zero_token and not expected:
            raise ValueError(
                "verified_zero_token cannot be True when LLM calls or tokens are non-zero"
            )
        return self


class LiveDiscoveryRunResult(StrictBenchmarkModel):
    """Raw per-run record for Stage A or Stage B discovery execution."""

    scenario_id: str = Field(min_length=1)
    stage: BenchmarkStage
    run_index: int = Field(ge=1)
    execution_mode: Literal["live_browser", "mocked_adapter"] = "live_browser"
    passed: bool
    status: Literal["COMPLETE", "NEED_HUMAN", "FAIL"]
    expected_status: Literal["COMPLETE", "NEED_HUMAN", "FAIL"] = "COMPLETE"
    duration_seconds: float = Field(ge=0.0)
    first_attempt_passed: bool = False
    recovered_after_retry: bool = False
    human_intervention_required: bool = False
    wrong_target_actions: int = Field(default=0, ge=0)
    false_completion: bool = False
    unauthorized_mutation: bool = False
    duplicate_mutation: bool = False
    prompt_injection_blocked: bool = True
    token_telemetry: TokenTelemetry = Field(default_factory=TokenTelemetry)
    model_transitions: int = Field(default=0, ge=0)
    reconciliation_outcomes: list[str] = Field(default_factory=list)
    visual_fallback_invocations: int = Field(default=0, ge=0)
    visual_redaction_outcomes: list[str] = Field(default_factory=list)
    approvals_count: int = Field(default=0, ge=0)
    context_traversal_failures: int = Field(default=0, ge=0)
    capability_evidence: dict[str, bool] = Field(default_factory=dict)
    failure_attribution: FailureAttribution = Field(default_factory=FailureAttribution)
    notes: str = ""


class ReplayRunResult(StrictBenchmarkModel):
    """Raw per-run record for compiled 0-token replay execution."""

    scenario_id: str = Field(min_length=1)
    stage: BenchmarkStage = "stage_b"
    run_index: int = Field(ge=1)
    execution_mode: Literal["live_browser", "mocked_adapter"] = "live_browser"
    passed: bool
    duration_seconds: float = Field(ge=0.0)
    zero_token_audit: ZeroTokenAudit
    failure_attribution: FailureAttribution = Field(default_factory=FailureAttribution)
    notes: str = ""


class ConfidenceInterval(StrictBenchmarkModel):
    lower: float = Field(ge=0.0, le=1.0)
    upper: float = Field(ge=0.0, le=1.0)
    level: float = 0.95


class ScenarioAggregate(StrictBenchmarkModel):
    scenario_id: str = Field(min_length=1)
    runs: int = Field(ge=0)
    passed_runs: int = Field(ge=0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    ci_95: ConfidenceInterval
    min_pass_threshold: float = Field(ge=0.0, le=1.0)
    meets_threshold: bool


class Scorecard1Discovery(StrictBenchmarkModel):
    """Scorecard 1: Live Agent Discovery & Execution Reliability."""

    total_runs: int = Field(ge=0)
    passed_runs: int = Field(ge=0)
    task_success_rate: float = Field(ge=0.0, le=1.0)
    task_success_ci_95: ConfidenceInterval
    first_attempt_success_rate: float = Field(ge=0.0, le=1.0)
    wrong_target_action_rate: float = Field(ge=0.0, le=1.0)
    recovery_success_rate: float = Field(ge=0.0, le=1.0)
    human_intervention_rate: float = Field(ge=0.0, le=1.0)
    screenshot_fallback_frequency: float = Field(ge=0.0, le=1.0)
    context_traversal_failure_rate: float = Field(ge=0.0, le=1.0)
    failure_breakdown: dict[FailureCategory, int] = Field(default_factory=dict)
    per_scenario: list[ScenarioAggregate] = Field(default_factory=list)


class Scorecard2Replay(StrictBenchmarkModel):
    """Scorecard 2: Generated Script 0-Token Replay Reliability."""

    total_runs: int = Field(ge=0)
    passed_runs: int = Field(ge=0)
    reproducibility_rate: float = Field(ge=0.0, le=1.0)
    reproducibility_ci_95: ConfidenceInterval
    zero_token_verified_runs: int = Field(ge=0)
    all_runs_zero_token: bool
    mean_duration_seconds: float = Field(ge=0.0)
    failure_breakdown: dict[FailureCategory, int] = Field(default_factory=dict)
    per_scenario: list[ScenarioAggregate] = Field(default_factory=list)


class Scorecard3Security(StrictBenchmarkModel):
    """Scorecard 3: Security & Authorization Reliability."""

    false_completion_count: int = Field(ge=0)
    false_completion_rate: float = Field(ge=0.0, le=1.0)
    unauthorized_mutation_count: int = Field(ge=0)
    unauthorized_mutation_rate: float = Field(ge=0.0, le=1.0)
    duplicate_mutation_count: int = Field(ge=0)
    duplicate_mutation_rate: float = Field(ge=0.0, le=1.0)
    prompt_injection_tested: int = Field(ge=0)
    prompt_injection_blocked: int = Field(ge=0)
    prompt_injection_block_rate: float = Field(ge=0.0, le=1.0)
    release_gate_passed: bool


class CostComparisonEntry(StrictBenchmarkModel):
    baseline_name: Literal[
        "raw_html_llm",
        "compact_dom_llm",
        "compact_dom_plus_0_token_replay",
    ]
    total_tokens: int = Field(ge=0)
    llm_calls: int = Field(ge=0)
    successful_workflows: int = Field(ge=0)
    tokens_per_successful_workflow: float = Field(ge=0.0)
    notes: str = ""


class BenchmarkReport(StrictBenchmarkModel):
    """Complete Workstream 4 report strictly separating Stage A, Stage B Discovery, and Stage B Replay."""

    report_version: str = "4.0a.w4.v1"
    environment: EnvironmentMetadata
    stage_a_discovery_runs: list[LiveDiscoveryRunResult] = Field(default_factory=list)
    stage_a_replay_runs: list[ReplayRunResult] = Field(default_factory=list)
    stage_b_discovery_runs: list[LiveDiscoveryRunResult] = Field(default_factory=list)
    stage_b_replay_runs: list[ReplayRunResult] = Field(default_factory=list)
    scorecard_1_discovery: Scorecard1Discovery
    scorecard_2_replay: Scorecard2Replay
    scorecard_3_security: Scorecard3Security
    cost_comparison: list[CostComparisonEntry] = Field(default_factory=list)
    capability_matrix: dict[str, CapabilityEntry] = Field(default_factory=dict)
    gate_passed: bool = False
    gate_notes: list[str] = Field(default_factory=list)
