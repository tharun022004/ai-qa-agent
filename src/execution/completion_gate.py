from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class CompletionDecision:
    complete: bool
    status: str
    reason: str


class CompletionGate:
    @staticmethod
    def evaluate(
        proposed_status: str,
        required_step_ids: Iterable[int],
        executed_step_ids: Iterable[int],
        required_assertion_ids: Iterable[int] | None,
        passed_assertion_ids: Iterable[int],
        unresolved_errors: bool = False,
        need_human: bool = False,
    ) -> CompletionDecision:
        required_steps = set(required_step_ids)
        executed_steps = set(executed_step_ids)
        required_assertions = set(required_assertion_ids or [])
        passed_assertions = set(passed_assertion_ids)

        if proposed_status == "NEED_HUMAN":
            return CompletionDecision(False, "NEED_HUMAN", "Human intervention requested")
        if proposed_status == "FAIL":
            return CompletionDecision(False, "FAIL", "Workflow execution failed")
        if proposed_status != "PROPOSE_DONE":
            return CompletionDecision(False, "CONTINUE", "Workflow is not ready for completion")
        if not required_steps.issubset(executed_steps):
            missing = sorted(required_steps - executed_steps)
            return CompletionDecision(False, "CONTINUE", f"Required steps incomplete: {missing}")
        if not required_assertions.issubset(passed_assertions):
            missing = sorted(required_assertions - passed_assertions)
            return CompletionDecision(False, "CONTINUE", f"Required assertions incomplete: {missing}")
        if unresolved_errors:
            return CompletionDecision(False, "FAIL", "Unresolved workflow errors remain")
        if need_human:
            return CompletionDecision(False, "NEED_HUMAN", "Unresolved human intervention remains")
        return CompletionDecision(True, "COMPLETE", "All completion requirements passed")
