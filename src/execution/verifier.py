from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol

from src.models.llm_contract import LLMResponse


class AssertionVerificationError(ValueError):
    pass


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
    def __init__(
        self,
        browser: BrowserReader,
        timeout_seconds: float = 10.0,
        poll_seconds: float = 0.05,
    ) -> None:
        self.browser = browser
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds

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
