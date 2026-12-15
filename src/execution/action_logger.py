from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.execution.policy_engine import SecretRedactor
from src.models.action_log import (
    ApprovalRecord,
    AssertionRecord,
    LocatorMetadata,
    ModelTransitionRecord,
    TokenTelemetry,
    VerifiedActionStep,
    VisualRedactionRecord,
    WorkflowExecutionLog,
)


class ActionLogger:
    def __init__(
        self,
        execution_id: str,
        test_name: str,
        output_path: str | Path = "logs/action_log.json",
        workflow_id: str | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.execution_id = execution_id
        self.test_name = test_name
        self.workflow_id = workflow_id
        self.output_path = Path(output_path)
        self.redactor = redactor or SecretRedactor()
        self.start_url: str | None = None
        self.steps: list[VerifiedActionStep] = []
        self.assertions: list[AssertionRecord] = []
        self.token_telemetry = TokenTelemetry()
        self.model_transitions: list[ModelTransitionRecord] = []
        self.approvals: list[ApprovalRecord] = []
        self.visual_fallback_invocations: int = 0
        self.visual_trigger_reasons: list[str] = []
        self.visual_redaction_outcomes: list[VisualRedactionRecord] = []

    def set_start_url(self, start_url: str) -> None:
        self.start_url = self.redactor.redact(start_url)

    def record_step(
        self,
        step_id: int,
        snapshot_id: str,
        page_url: str,
        action: str,
        locator: LocatorMetadata,
        execution_status: str = "success",
        verification_status: str = "passed",
        retry_count: int = 0,
        error_category: str | None = None,
        error_reason: str | None = None,
        value_ref: str | None = None,
        value: str | None = None,
        reconciliation_outcome: str | None = None,
        context_chain: list[Any] | None = None,
    ) -> VerifiedActionStep:
        step = VerifiedActionStep(
            step_id=step_id,
            snapshot_id=snapshot_id,
            page_url=self.redactor.redact(page_url),
            action=action,
            locator=locator,
            execution_status=execution_status,
            verification_status=verification_status,
            retry_count=retry_count,
            timestamp=datetime.now(timezone.utc),
            error_category=self.redactor.redact(error_category) if error_category else None,
            error_reason=self.redactor.redact(error_reason) if error_reason else None,
            value_ref=value_ref,
            value=self.redactor.redact(value) if value is not None else None,
            reconciliation_outcome=reconciliation_outcome,
            context_chain=list(context_chain or []),
        )
        self.steps.append(step)
        return step

    def record_assertion(self, assertion: Mapping[str, Any]) -> AssertionRecord:
        record = AssertionRecord(
            step_id=int(assertion["step_id"]),
            cmd=assertion["cmd"],
            operator=assertion["operator"],
            expected=self.redactor.redact(assertion["expected"]),
            actual=self.redactor.redact(assertion.get("actual")),
            passed=bool(assertion["passed"]),
            locator_ref=assertion.get("locator_ref"),
            locator=assertion.get("locator"),
            page_url=self.redactor.redact(assertion.get("page_url")),
            attribute=assertion.get("attribute"),
            error_reason=(
                self.redactor.redact(assertion["error_reason"])
                if assertion.get("error_reason")
                else None
            ),
            context_chain=list(assertion.get("context_chain") or []),
        )
        self.assertions.append(record)
        return record

    def update_telemetry(self, telemetry: TokenTelemetry) -> None:
        self.token_telemetry = telemetry

    def record_model_transition(
        self,
        *,
        turn: int,
        from_model: str,
        to_model: str,
        reason: str,
        http_status: int | None = None,
        retry_count: int = 0,
        timestamp: datetime | None = None,
    ) -> ModelTransitionRecord:
        record = ModelTransitionRecord(
            turn=max(1, turn),
            from_model=str(self.redactor.redact(from_model)),
            to_model=str(self.redactor.redact(to_model)),
            reason=str(self.redactor.redact(reason))[:500] or "fallback",
            http_status=http_status,
            retry_count=max(0, int(retry_count)),
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        self.model_transitions.append(record)
        return record

    def record_approval(self, record: ApprovalRecord) -> ApprovalRecord:
        sanitized = ApprovalRecord(
            run_id=record.run_id,
            action_hash=record.action_hash,
            approver_id=str(self.redactor.redact(record.approver_id)),
            timestamp=record.timestamp,
            decision=record.decision,
            operation=str(self.redactor.redact(record.operation)),
            risk_tier=record.risk_tier,
            target_label=str(self.redactor.redact(record.target_label)),
        )
        self.approvals.append(sanitized)
        return sanitized

    def record_visual_event(
        self,
        *,
        turn: int,
        trigger_reason: str,
        outcome: str,
        blocked_reason: str | None = None,
        masked_region_count: int = 0,
        timestamp: datetime | None = None,
    ) -> VisualRedactionRecord:
        sanitized_reason = str(self.redactor.redact(trigger_reason))[:200] or "visual_fallback"
        sanitized_block = (
            str(self.redactor.redact(blocked_reason))[:500]
            if blocked_reason is not None
            else None
        )
        record = VisualRedactionRecord(
            turn=max(1, int(turn)),
            trigger_reason=sanitized_reason,
            outcome=outcome,  # type: ignore[arg-type]
            blocked_reason=sanitized_block,
            masked_region_count=max(0, int(masked_region_count)),
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        if outcome in {"redacted_and_sent", "blocked_fail_closed"}:
            self.visual_fallback_invocations += 1
        if sanitized_reason not in self.visual_trigger_reasons:
            self.visual_trigger_reasons.append(sanitized_reason)
        self.visual_redaction_outcomes.append(record)
        return record

    def build_log(
        self,
        status: str = "RUNNING",
    ) -> WorkflowExecutionLog:
        return WorkflowExecutionLog(
            execution_id=self.execution_id,
            test_name=self.test_name,
            status=status,
            start_url=self.start_url,
            steps=self.steps,
            assertions=self.assertions,
            token_telemetry=self.token_telemetry,
            model_transitions=self.model_transitions,
            approvals=self.approvals,
            visual_fallback_invocations=self.visual_fallback_invocations,
            visual_trigger_reasons=self.visual_trigger_reasons,
            visual_redaction_outcomes=self.visual_redaction_outcomes,
            workflow_id=self.workflow_id,
        )

    def save(self, status: str = "RUNNING") -> WorkflowExecutionLog:
        log = self.build_log(status)
        payload = self.redactor.redact(log.model_dump(mode="json"))
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return log
