import os
import re
from collections.abc import Iterable
from typing import Any, Literal, Mapping

from config.settings import TrustedSettings, load_settings
from src.models.llm_contract import LLMResponse


ActionRisk = Literal["read_only", "reversible_ui", "state_changing", "destructive"]
AUTHORIZED_COMMANDS = {
    "click", "fill", "select", "assert_visible", "assert_text",
    "assert_url", "assert_attribute", "assert_count", "assert_value",
}


class PolicyViolationError(ValueError):
    pass


class DomainNotAllowedError(PolicyViolationError):
    pass


class SecretResolutionError(PolicyViolationError):
    pass


class PromptInjectionError(PolicyViolationError):
    pass


class SecretRedactor:
    def __init__(self, secrets: Iterable[str] | None = None) -> None:
        self._secrets = {secret for secret in secrets or [] if secret}

    def add(self, secret: str) -> None:
        if secret:
            self._secrets.add(secret)

    def redact(self, value: Any) -> Any:
        if isinstance(value, str):
            text = value
            for secret in sorted(self._secrets, key=len, reverse=True):
                text = text.replace(secret, "[REDACTED]")
            return re.sub(r"(?i)(password|secret|token)\s*[=:]\s*\S+", r"\1=[REDACTED]", text)
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact(item) for item in value)
        return value

    __call__ = redact


class PolicyEngine:
    def __init__(
        self,
        redactor: SecretRedactor | None = None,
        settings: TrustedSettings | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.redactor = redactor or SecretRedactor()

    def validate_domain(self, url: str) -> str:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or host not in self.settings.allowed_domain_set:
            raise DomainNotAllowedError(
                f"Navigation blocked outside trusted allowed_domains: {host or url}"
            )
        return url

    def validate_start_url(self, start_url: str) -> str:
        return self.validate_domain(start_url)

    def resolve_secret(self, value_ref: str) -> str:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", value_ref):
            raise SecretResolutionError("value_ref must be an uppercase environment variable name")
        value = os.getenv(value_ref)
        if value is None:
            raise SecretResolutionError(f"Environment variable {value_ref} is not set")
        self.redactor.add(value)
        return value

    def resolve_value_ref(self, value_ref: str) -> str:
        return self.resolve_secret(value_ref)

    def classify_action(
        self,
        action: Any,
        metadata: Mapping[str, Any] | None = None,
    ) -> ActionRisk:
        metadata = metadata or {}
        cmd = action.get("cmd") if isinstance(action, Mapping) else getattr(action, "cmd", None)
        text = " ".join([
            str(cmd or ""),
            str(metadata.get("tag", "")),
            str(metadata.get("role", "")),
            str(metadata.get("accessible_name", "")),
            str(metadata.get("label", "")),
            str(metadata.get("visible_label", "")),
            str(metadata.get("context_container", "")),
        ]).lower()

        destructive = ("delete", "remove", "pay", "purchase", "cancel order", "destroy")
        state_changing = ("submit", "checkout", "create", "save", "update", "confirm", "send")
        reversible = ("toggle", "filter", "sort", "open", "dropdown", "select", "tab")
        read_only = ("search", "view", "navigate", "pagination", "next", "previous")

        if any(keyword in text for keyword in destructive):
            return "destructive"
        if any(keyword in text for keyword in state_changing):
            return "state_changing"
        if cmd in {"fill", "select"} or any(keyword in text for keyword in reversible):
            return "reversible_ui"
        if any(keyword in text for keyword in read_only):
            return "read_only"
        if cmd in {"assert_visible", "assert_text", "assert_url", "assert_attribute", "assert_count", "assert_value"}:
            return "read_only"
        if cmd == "click":
            return "reversible_ui"
        return "reversible_ui"

    def wrap_untrusted_dom(self, payload: str) -> str:
        if "<html" in payload.lower() or "getpagesource" in payload.lower():
            raise PromptInjectionError("Raw HTML is not permitted in untrusted DOM payload")
        if (
            "//@" in payload
            or "//*" in payload
            or "normalize-space(" in payload
            or "xpath" in payload.lower()
        ):
            raise PromptInjectionError("XPath content is not permitted in LLM payload")
        return (
            "<<<<UNTRUSTED_PAGE_ELEMENTS_START>>>>\n"
            f"{payload}\n"
            "<<<<UNTRUSTED_PAGE_ELEMENTS_END>>>>"
        )

    def validate_llm_response(
        self,
        response: LLMResponse,
        allowed_snapshot_id: str,
        allowed_value_refs: Iterable[str] | None = None,
    ) -> LLMResponse:
        if response.snapshot_id != allowed_snapshot_id:
            raise PolicyViolationError(
                "LLM action snapshot_id is stale or mismatched"
            )
        authorized_refs = (
            set(allowed_value_refs) if allowed_value_refs is not None else None
        )
        for action in response.actions:
            cmd = getattr(action, "cmd", None)
            if cmd not in AUTHORIZED_COMMANDS:
                raise PromptInjectionError(f"Unauthorized LLM command: {cmd}")
            value_ref = getattr(action, "value_ref", None)
            if (
                value_ref is not None
                and authorized_refs is not None
                and value_ref not in authorized_refs
            ):
                raise PromptInjectionError(
                    "LLM action used a value_ref not authorized by workflow input"
                )
        for assertion in response.assertions:
            cmd = getattr(assertion, "cmd", None)
            if cmd not in AUTHORIZED_COMMANDS:
                raise PromptInjectionError(f"Unauthorized LLM assertion: {cmd}")
        return response
