from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from src.browser.snapshot_manager import SnapshotManager
from src.execution.policy_engine import SecretRedactor


@dataclass(frozen=True)
class ActionLedgerEntry:
    turn: int
    step_id: int
    action: str
    target_label: str
    item_context: str
    url_before: str
    url_after: str
    dom_delta: str
    outcome: str
    reconciliation_outcome: str | None = None

    def format_line(self) -> str:
        safe_target = " ".join(self.target_label.split())[:80] or "page"
        safe_item = " ".join(self.item_context.split())[:60] or "none"
        url_delta = (
            self.url_before
            if self.url_before == self.url_after
            else f"{self.url_before}->{self.url_after}"
        )
        reconciliation = (
            f" reconciliation={self.reconciliation_outcome}"
            if self.reconciliation_outcome
            else ""
        )
        return (
            f"LEDGER step={self.step_id} {self.action.upper()} "
            f"target={safe_target!r} item={safe_item!r} "
            f"url_delta={url_delta} dom_delta={self.dom_delta} "
            f"outcome={self.outcome}{reconciliation}"
        )


class HistoryManager:
    """Maintains sliding-window turn summaries and a structured Action Ledger."""

    def __init__(
        self,
        redactor: SecretRedactor | None = None,
        max_turn_entries: int = 5,
        max_ledger_entries: int = 20,
    ) -> None:
        self.redactor = redactor or SecretRedactor()
        self.max_turn_entries = max(1, max_turn_entries)
        self.max_ledger_entries = max(1, max_ledger_entries)
        self._turn_summaries: list[str] = []
        self._ledger: list[ActionLedgerEntry] = []

    @property
    def ledger(self) -> list[ActionLedgerEntry]:
        return list(self._ledger)

    @property
    def turn_summaries(self) -> list[str]:
        return list(self._turn_summaries)

    def _sanitize_text(self, value: str) -> str:
        redacted = str(self.redactor.redact(value or ""))
        if "//@" in redacted or "normalize-space(" in redacted or "<html" in redacted.lower():
            return "[sanitized]"
        return " ".join(redacted.split())

    def _sanitize_url(self, url: str) -> str:
        if not url:
            return ""
        safe = SnapshotManager._sanitize_prompt_url(url)
        return str(self.redactor.redact(safe))

    def record_action(
        self,
        *,
        turn: int,
        step_id: int,
        action: str,
        target_label: str,
        item_context: str,
        url_before: str,
        url_after: str,
        dom_delta: str,
        outcome: str,
        reconciliation_outcome: str | None = None,
    ) -> ActionLedgerEntry:
        entry = ActionLedgerEntry(
            turn=turn,
            step_id=step_id,
            action=self._sanitize_text(action).upper(),
            target_label=self._sanitize_text(target_label),
            item_context=self._sanitize_text(item_context),
            url_before=self._sanitize_url(url_before),
            url_after=self._sanitize_url(url_after),
            dom_delta=self._sanitize_text(dom_delta),
            outcome=self._sanitize_text(outcome),
            reconciliation_outcome=reconciliation_outcome,
        )
        self._ledger = [*self._ledger, entry][-self.max_ledger_entries:]
        return entry

    def record_turn(
        self,
        *,
        turn: int,
        proposed_status: str,
        decision_reason: str,
        executed_step_ids: Iterable[int],
        passed_assertion_count: int,
        action_summaries: list[str],
        assertion_summaries: list[str],
    ) -> str:
        completed_steps = sorted(executed_step_ids)
        if len(completed_steps) > 20:
            completed_summary = f"{completed_steps[:20]} (+{len(completed_steps) - 20} more)"
        else:
            completed_summary = str(completed_steps)
        safe_reason = self._sanitize_text(decision_reason)[:200]
        entry = (
            f"Turn {turn + 1}: {proposed_status}; "
            f"completed_steps={completed_summary}; "
            f"passed_assertions={passed_assertion_count}; "
            f"actions=[{', '.join(action_summaries)}]; "
            f"assertions=[{', '.join(assertion_summaries)}]; "
            f"gate={safe_reason}"
        )
        self._turn_summaries = [*self._turn_summaries, entry[:1200]][-self.max_turn_entries:]
        return entry

    def format_prompt_history(self) -> str:
        lines: list[str] = []
        if self._turn_summaries:
            lines.extend(f"- {item}" for item in self._turn_summaries[-self.max_turn_entries:])
        if self._ledger:
            lines.append("ACTION_LEDGER:")
            lines.extend(f"- {entry.format_line()}" for entry in self._ledger)
        return "\n".join(lines)
