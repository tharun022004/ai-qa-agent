from enum import Enum
from typing import Literal

from src.browser.mcp_client import (
    ElementClickInterceptedAdapterError,
    MCPDisconnectedError,
    NoSuchElementAdapterError,
    SchemaValidationAdapterError,
    StaleElementAdapterError,
    TimeoutAdapterError,
)


DispatchState = Literal[
    "never_dispatched",
    "dispatched_outcome_confirmed",
    "dispatched_outcome_unknown",
]
RiskClass = Literal["read_only", "reversible_ui", "state_changing", "destructive"]


class ErrorCategory(str, Enum):
    NO_SUCH_ELEMENT = "no_such_element"
    STALE_ELEMENT = "stale_element"
    CLICK_INTERCEPTED = "element_click_intercepted"
    TIMEOUT = "timeout"
    AUTH_VALIDATION = "auth_validation"
    MCP_DISCONNECTED = "mcp_disconnected"
    UNKNOWN = "unknown"


class RetryDecision:
    def __init__(
        self,
        allowed: bool,
        escalation: Literal["CONTINUE", "NEED_HUMAN", "FAIL"],
        reason: str,
    ) -> None:
        self.allowed = allowed
        self.escalation = escalation
        self.reason = reason


class RetryManager:
    def __init__(self, max_retries: int = 3) -> None:
        self.max_retries = max_retries

    def classify_error(self, error: BaseException | str) -> ErrorCategory:
        if isinstance(error, NoSuchElementAdapterError):
            return ErrorCategory.NO_SUCH_ELEMENT
        if isinstance(error, StaleElementAdapterError):
            return ErrorCategory.STALE_ELEMENT
        if isinstance(error, ElementClickInterceptedAdapterError):
            return ErrorCategory.CLICK_INTERCEPTED
        if isinstance(error, TimeoutAdapterError):
            return ErrorCategory.TIMEOUT
        if isinstance(error, MCPDisconnectedError):
            return ErrorCategory.MCP_DISCONNECTED
        if isinstance(error, SchemaValidationAdapterError):
            return ErrorCategory.AUTH_VALIDATION
        text = str(error).lower()
        if "stale" in text:
            return ErrorCategory.STALE_ELEMENT
        if "no such element" in text:
            return ErrorCategory.NO_SUCH_ELEMENT
        if "intercept" in text:
            return ErrorCategory.CLICK_INTERCEPTED
        if "timeout" in text or "timed out" in text:
            return ErrorCategory.TIMEOUT
        if "auth" in text or "validation" in text:
            return ErrorCategory.AUTH_VALIDATION
        if "disconnect" in text or "broken pipe" in text:
            return ErrorCategory.MCP_DISCONNECTED
        return ErrorCategory.UNKNOWN

    def decide(
        self,
        risk: RiskClass,
        dispatch_state: DispatchState,
        retry_count: int,
        error: BaseException | str | None = None,
        category: ErrorCategory | None = None,
    ) -> RetryDecision:
        category = category or (
            self.classify_error(error) if error is not None else ErrorCategory.UNKNOWN
        )
        if dispatch_state == "dispatched_outcome_unknown":
            return RetryDecision(False, "NEED_HUMAN", "Unknown browser outcome")
        if risk in {"state_changing", "destructive"}:
            return RetryDecision(
                False,
                "NEED_HUMAN" if risk == "destructive" else "FAIL",
                "Automatic retry blocked for state-changing or destructive action",
            )
        if category in {
            ErrorCategory.AUTH_VALIDATION,
            ErrorCategory.MCP_DISCONNECTED,
            ErrorCategory.UNKNOWN,
        }:
            return RetryDecision(False, "FAIL", f"Failure category blocks retry: {category.value}")
        if retry_count >= self.max_retries:
            return RetryDecision(False, "NEED_HUMAN", "Retry limit reached")
        if risk in {"read_only", "reversible_ui"} and category in {
            ErrorCategory.NO_SUCH_ELEMENT,
            ErrorCategory.STALE_ELEMENT,
            ErrorCategory.CLICK_INTERCEPTED,
            ErrorCategory.TIMEOUT,
        }:
            return RetryDecision(True, "CONTINUE", "Safe retry after DOM refresh")
        return RetryDecision(False, "FAIL", "No safe retry path")
