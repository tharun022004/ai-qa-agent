from __future__ import annotations

import asyncio
import inspect
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping, Protocol

from src.models.llm_contract import LLMResponse


class AssertionVerificationError(ValueError):
    pass


ReconciliationOutcome = Literal[
    "CONFIRMED_COMPLETED",
    "CONFIRMED_NOT_EXECUTED",
    "UNKNOWN",
]


@dataclass(frozen=True)
class ReconciliationResult:
    outcome: ReconciliationOutcome
    signal_tier: int | None = None
    evidence: str = ""
    reason: str = ""


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    actual: Any = None
    reason: str = ""


class BrowserReader(Protocol):
    async def execute_script(self, script: str, args: list[Any] | None = None) -> Any: ...
    async def get_current_url(self) -> str: ...
    async def get_element_text(
        self, by: str, value: str, timeout_ms: int | None = None
    ) -> str: ...
    async def get_element_attribute(
        self, by: str, value: str, attribute: str, timeout_ms: int | None = None
    ) -> str: ...


class Verifier:
    _COMPLETION_BANNER_RE = re.compile(
        r"\b(success|succeeded|confirmed|confirmation|submitted|saved|created|"
        r"completed|order placed|thank you)\b",
        re.IGNORECASE,
    )
    _REJECTION_BANNER_RE = re.compile(
        r"\b(validation|invalid|required|not submitted|failed to|declined|"
        r"rejected|could not be processed|error)\b",
        re.IGNORECASE,
    )

    def __init__(
        self,
        browser: BrowserReader,
        timeout_seconds: float = 10.0,
        poll_seconds: float = 0.05,
        state_probe: Callable[[Mapping[str, Any]], Any] | None = None,
    ) -> None:
        self.browser = browser
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds
        self.state_probe = state_probe

    async def capture_reconciliation_baseline(
        self,
        locator: str | None = None,
    ) -> dict[str, Any]:
        current_url = ""
        try:
            current_url = await self.browser.get_current_url()
        except Exception:
            current_url = ""

        script = (
            "return (function(locator){"
            "const norm=v=>String(v||'').replace(/\\s+/g,' ').trim();"
            "const txIds=[];"
            "const txNodes=document.querySelectorAll("
            "'[data-transaction-id],[data-record-id],[data-order-id],[data-tx-id]');"
            "txNodes.forEach(n=>{"
            "const id=n.getAttribute('data-transaction-id')||n.getAttribute('data-record-id')"
            "||n.getAttribute('data-order-id')||n.getAttribute('data-tx-id');"
            "if(id)txIds.push(norm(id));"
            "});"
            "const bodyText=norm(document.body?document.body.innerText:'');"
            "const matches=bodyText.match(/\\b(?:TXN|ORD|ORDER|INV|REF)-[A-Z0-9-]{3,}\\b/gi)||[];"
            "matches.forEach(m=>txIds.push(norm(m)));"
            "const alerts=[];"
            "document.querySelectorAll(\"[role='alert'],[role='status'],.alert,.error,.success,.validation-summary-errors\")"
            ".forEach(n=>{"
            "if(n.hidden)return;"
            "const s=window.getComputedStyle(n);"
            "if(s.display==='none'||s.visibility==='hidden'||parseFloat(s.opacity||'1')===0)return;"
            "const t=norm(n.textContent);if(t)alerts.push(t.slice(0,200));"
            "});"
            "const records=[];"
            "document.querySelectorAll(\"tr,[role='row'],[data-record-id],[data-testid*='order'],.order\")"
            ".forEach(n=>{"
            "if(n.hidden)return;"
            "const t=norm(n.textContent);if(t)records.push(t.slice(0,120));"
            "});"
            "let liveValue=null,targetPresent=null;"
            "if(locator){try{"
            "const el=document.evaluate(locator,document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;"
            "targetPresent=!!el;"
            "if(el&&('value' in el))liveValue=el.value;"
            "}catch(_e){}}"
            "return {supported:true,tx_ids:Array.from(new Set(txIds)),"
            "alerts:Array.from(new Set(alerts)),records:records,"
            "live_value:liveValue,target_present:targetPresent};"
            "})(arguments[0]);"
        )
        try:
            observed = await self.browser.execute_script(script, [locator])
        except Exception:
            observed = None
        if not isinstance(observed, dict) or not observed.get("supported"):
            return {"supported": False, "url": current_url}
        observed["url"] = current_url
        return observed

    async def reconcile_unknown_outcome(
        self,
        action: Mapping[str, Any],
        *,
        risk: str,
        pre_state: Mapping[str, Any] | None = None,
        locator: str | None = None,
        expected_value: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> ReconciliationResult:
        pre = dict(pre_state or {})
        post = await self.capture_reconciliation_baseline(locator=locator)

        # Priority 1: Unique transaction / record ID newly created
        if post.get("supported"):
            pre_tx = set(pre.get("tx_ids") or [])
            new_tx = [
                tx_id for tx_id in (post.get("tx_ids") or [])
                if tx_id and tx_id not in pre_tx
            ]
            if new_tx:
                return ReconciliationResult(
                    outcome="CONFIRMED_COMPLETED",
                    signal_tier=1,
                    evidence=str(new_tx[0]),
                    reason=f"Confirmed completion via new transaction/record ID {new_tx[0]!r}",
                )

        # Priority 2: Authorized read-only backend / API state probe
        if self.state_probe is not None:
            probe_result = self.state_probe({
                "action": dict(action),
                "risk": risk,
                "pre_state": pre,
                "post_state": post,
                "metadata": dict(metadata or {}),
            })
            if inspect.isawaitable(probe_result):
                probe_result = await probe_result
            if isinstance(probe_result, ReconciliationResult):
                if probe_result.outcome != "UNKNOWN":
                    return probe_result
            elif isinstance(probe_result, Mapping):
                probe_outcome = probe_result.get("outcome")
                if probe_outcome in {"CONFIRMED_COMPLETED", "CONFIRMED_NOT_EXECUTED"}:
                    return ReconciliationResult(
                        outcome=probe_outcome,
                        signal_tier=2,
                        evidence=str(probe_result.get("evidence") or ""),
                        reason=str(
                            probe_result.get("reason")
                            or f"Authoritative backend/API state check returned {probe_outcome}"
                        ),
                    )
            elif probe_result in {"CONFIRMED_COMPLETED", "CONFIRMED_NOT_EXECUTED"}:
                return ReconciliationResult(
                    outcome=probe_result,
                    signal_tier=2,
                    evidence="state_probe",
                    reason=f"Authoritative backend/API state check returned {probe_result}",
                )

        # Priority 3: Updated target record list
        if post.get("supported") and pre.get("supported"):
            if post.get("record_list_confirmed_not_executed") is True:
                return ReconciliationResult(
                    outcome="CONFIRMED_NOT_EXECUTED",
                    signal_tier=3,
                    evidence="record_list",
                    reason="Target record list explicitly confirmed mutation did not execute",
                )
            pre_records = list(pre.get("records") or [])
            post_records = list(post.get("records") or [])
            if len(post_records) > len(pre_records):
                added = [item for item in post_records if item not in pre_records]
                evidence = added[0] if added else f"count {len(pre_records)}->{len(post_records)}"
                return ReconciliationResult(
                    outcome="CONFIRMED_COMPLETED",
                    signal_tier=3,
                    evidence=evidence,
                    reason="Confirmed completion via updated target record list",
                )

        # Priority 4: Explicit confirmation or rejection/validation message
        if post.get("supported"):
            pre_alerts = set(pre.get("alerts") or [])
            new_alerts = [
                alert for alert in (post.get("alerts") or [])
                if alert and alert not in pre_alerts
            ]
            for alert in new_alerts:
                if self._REJECTION_BANNER_RE.search(alert):
                    return ReconciliationResult(
                        outcome="CONFIRMED_NOT_EXECUTED",
                        signal_tier=4,
                        evidence=alert,
                        reason=f"Confirmed non-execution via explicit rejection message: {alert}",
                    )
                if self._COMPLETION_BANNER_RE.search(alert):
                    return ReconciliationResult(
                        outcome="CONFIRMED_COMPLETED",
                        signal_tier=4,
                        evidence=alert,
                        reason=f"Confirmed completion via explicit confirmation message: {alert}",
                    )

        # Priority 5: Other observable UI evidence (fail closed for state-changing submit clicks!)
        cmd = str(action.get("cmd") or "").lower()
        if post.get("supported") and cmd in {"fill", "select"} and expected_value is not None:
            live_value = post.get("live_value")
            pre_value = pre.get("live_value")
            if live_value is not None and str(live_value) == str(expected_value):
                return ReconciliationResult(
                    outcome="CONFIRMED_COMPLETED",
                    signal_tier=5,
                    evidence=f"{cmd}_value_matched",
                    reason=f"Confirmed {cmd} applied to live target control",
                )
            if (
                post.get("target_present") is True
                and live_value is not None
                and pre_value is not None
                and str(live_value) == str(pre_value)
                and str(live_value) != str(expected_value)
                and post.get("url") == pre.get("url")
            ):
                return ReconciliationResult(
                    outcome="CONFIRMED_NOT_EXECUTED",
                    signal_tier=5,
                    evidence=f"{cmd}_value_unchanged",
                    reason=f"Confirmed {cmd} did not update target control value",
                )

        return ReconciliationResult(
            outcome="UNKNOWN",
            signal_tier=None,
            evidence="",
            reason=(
                "No deterministic transaction ID, API check, record update, "
                "or explicit feedback confirmed execution status"
            ),
        )

    async def verify_execution(self, interaction_result: str | Any) -> VerificationResult:
        if isinstance(interaction_result, BaseException):
            return VerificationResult(False, reason=str(interaction_result))
        if not interaction_result:
            return VerificationResult(False, reason="Browser interaction returned no confirmation")
        text = str(interaction_result).lower()
        if "error" in text:
            return VerificationResult(False, reason=str(interaction_result))
        return VerificationResult(True)

    async def _read_actual(self, assertion: Mapping[str, Any]) -> Any:
        cmd = assertion["cmd"]
        context_chain = assertion.get("context_chain") or []
        if context_chain and cmd != "assert_url" and hasattr(self.browser, "read_element_in_context"):
            return await self.browser.read_element_in_context(
                cmd,
                assertion.get("by", "xpath"),
                assertion["locator"],
                context_chain,
                attribute=assertion.get("attribute"),
            )
        if cmd == "assert_visible":
            by = assertion.get("by", "xpath")
            value = assertion["locator"]
            script = (
                f"return (() => {{ const e = document.evaluate("
                f"{value!r}, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null"
                f").singleNodeValue; return !!(e && e.getBoundingClientRect().width > 0); }})();"
            )
            return await self.browser.execute_script(script)
        if cmd == "assert_text":
            return await self.browser.get_element_text(
                assertion.get("by", "xpath"),
                assertion["locator"],
            )
        if cmd == "assert_url":
            return await self.browser.get_current_url()
        if cmd == "assert_attribute":
            return await self.browser.get_element_attribute(
                assertion.get("by", "xpath"),
                assertion["locator"],
                assertion["attribute"],
            )
        if cmd == "assert_value":
            script = (
                f"return document.evaluate({assertion['locator']!r}, document, null,"
                " XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue?.value;"
            )
            return await self.browser.execute_script(script)
        if cmd == "assert_count":
            script = (
                f"return document.evaluate({assertion['locator']!r}, document, null,"
                " XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null).snapshotLength;"
            )
            return await self.browser.execute_script(script)
        raise AssertionVerificationError(f"Unsupported assertion command: {cmd}")

    @staticmethod
    def evaluate_operator(actual: Any, operator: str, expected: Any) -> bool:
        if operator == "not_visible":
            return actual is False or actual is None
        if operator == "equals":
            return str(actual) == str(expected)
        if operator == "contains":
            return str(expected) in str(actual)
        if operator == "regex":
            try:
                return re.search(str(expected), str(actual)) is not None
            except re.error as exc:
                raise AssertionVerificationError(f"Invalid assertion regex: {exc}") from exc
        if operator == "gte":
            return float(actual) >= float(expected)
        if operator == "lte":
            return float(actual) <= float(expected)
        raise AssertionVerificationError(f"Unsupported assertion operator: {operator}")

    async def verify_assertion(
        self,
        assertion: Mapping[str, Any],
    ) -> VerificationResult:
        deadline = time.monotonic() + self.timeout_seconds
        last_actual: Any = None
        while time.monotonic() < deadline:
            try:
                last_actual = await self._read_actual(assertion)
                operator = str(assertion.get("operator", "equals"))
                passed = self.evaluate_operator(
                    last_actual,
                    operator,
                    assertion.get("expected"),
                )
                if passed:
                    return VerificationResult(True, actual=last_actual)
            except AssertionVerificationError:
                raise
            except Exception as exc:
                last_actual = exc
            await asyncio.sleep(self.poll_seconds)
        return VerificationResult(
            False,
            actual=last_actual,
            reason=f"Assertion timed out: expected {assertion.get('operator')} "
                   f"{assertion.get('expected')}, last actual {last_actual}",
        )

    async def verify_outcome(
        self,
        assertions: list[Mapping[str, Any]],
    ) -> list[VerificationResult]:
        return [await self.verify_assertion(assertion) for assertion in assertions]
