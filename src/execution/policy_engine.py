import hashlib
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, Mapping
from urllib.parse import urljoin, urlsplit

from config.settings import TrustedSettings, load_settings
from src.models.action_log import ApprovalRecord
from src.models.llm_contract import LLMResponse
from src.models.workflow import AllowedMutation, WorkflowInput


ActionRisk = Literal["read_only", "reversible_ui", "state_changing", "destructive"]
AuthorizationTier = Literal[
    "read_only",
    "reversible_ui",
    "ordinary_state_changing",
    "sensitive_state_changing",
    "destructive_irreversible",
]
_TIER_TO_LEGACY_RISK: dict[AuthorizationTier, ActionRisk] = {
    "read_only": "read_only",
    "reversible_ui": "reversible_ui",
    "ordinary_state_changing": "state_changing",
    "sensitive_state_changing": "state_changing",
    "destructive_irreversible": "destructive",
}
_DISALLOWED_APPROVER_IDS = {
    "llm",
    "agent",
    "model",
    "assistant",
    "system",
    "ai",
    "bot",
    "auto",
    "self",
}


@dataclass(frozen=True)
class AuthorizationDecision:
    tier: AuthorizationTier
    legacy_risk: ActionRisk
    allowed: bool
    requires_approval: bool
    operation: str
    resource_type: str
    expected_impact: str
    reason: str
    matched_mutation: AllowedMutation | None = None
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
        allow_idempotent_state_changing_retry: bool = False,
    ) -> None:
        self.settings = settings or load_settings()
        self.redactor = redactor or SecretRedactor()
        self.allow_idempotent_state_changing_retry = allow_idempotent_state_changing_retry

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

    def validate_link_destination(self, current_url: str, href: str | None) -> str:
        self.validate_domain(current_url)
        if href is None:
            return current_url

        raw_href = href.strip()
        if not raw_href or raw_href.startswith("#"):
            return urljoin(current_url, raw_href)

        try:
            destination = urljoin(current_url, raw_href)
            parsed = urlsplit(destination)
            host = (parsed.hostname or "").lower()
            port = parsed.port
            current = urlsplit(current_url)
            current_port = current.port
        except ValueError as exc:
            raise DomainNotAllowedError("Link destination is invalid") from exc

        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not host
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise DomainNotAllowedError(
                "Link destination must be an HTTP(S) URL without credentials"
            )

        if port is None:
            port = 443 if parsed.scheme.lower() == "https" else 80
        if current_port is None:
            current_port = 443 if current.scheme.lower() == "https" else 80
        same_origin = (
            parsed.scheme.lower() == current.scheme.lower()
            and host == (current.hostname or "").lower()
            and port == current_port
        )
        if not same_origin and host not in self.settings.allowed_domain_set:
            raise DomainNotAllowedError(
                f"Link destination blocked outside trusted allowed_domains: {host}"
            )
        return destination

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
        decision = self.evaluate_authorization(action, metadata)
        return decision.legacy_risk

    @staticmethod
    def _infer_operation_and_resource(
        cmd: str,
        label_text: str,
        context_text: str,
    ) -> tuple[str, str]:
        combined = f"{label_text} {context_text}".lower()
        operation = cmd or "click"
        for candidate, pattern in (
            ("delete", r"\b(delete|destroy|erase|purge|remove)\b"),
            ("cancel", r"\b(cancel)\b"),
            ("purchase", r"\b(purchase|buy|place order)\b"),
            ("pay", r"\b(pay|charge|wire|transfer)\b"),
            ("checkout", r"\b(checkout)\b"),
            ("login", r"\b(log ?in|sign ?in)\b"),
            ("logout", r"\b(log ?out|sign ?out)\b"),
            ("create", r"\b(create|new|add|register)\b"),
            ("update", r"\b(update|save|edit|modify)\b"),
            ("submit", r"\b(submit|confirm|send|apply)\b"),
            ("filter", r"\b(filter|sort|clear|reset|toggle|expand|collapse|search)\b"),
        ):
            if re.search(pattern, combined):
                operation = candidate
                break

        resource = "ui"
        for candidate, pattern in (
            ("account", r"\b(account|user|member|profile)\b"),
            ("payment", r"\b(payment|billing|card|invoice|funds|transfer)\b"),
            ("order", r"\b(order|checkout|subscription)\b"),
            ("cart", r"\b(cart|basket)\b"),
            ("session", r"\b(log ?in|sign ?in|log ?out|sign ?out|session|auth)\b"),
            ("settings", r"\b(setting|permission|role|config|admin)\b"),
            ("record", r"\b(record|item|entry|product)\b"),
            ("form", r"\bform\b"),
        ):
            if re.search(pattern, combined):
                resource = candidate
                break
        return operation, resource

    @staticmethod
    def _scope_matches(
        permitted_scope: str,
        page_url: str,
        context_container: str,
    ) -> bool:
        scope = permitted_scope.strip().lower()
        if not scope or scope == "*":
            return True
        parsed_path = urlsplit(page_url).path.lower() if page_url else ""
        container = context_container.strip().lower()
        if scope.startswith("/"):
            return parsed_path.startswith(scope)
        if scope.startswith("form") or scope.startswith("section") or scope.startswith("#"):
            return scope in container
        return scope in page_url.lower() or scope in container

    def evaluate_authorization(
        self,
        action: Any,
        metadata: Mapping[str, Any] | None = None,
        *,
        workflow: WorkflowInput | None = None,
        current_url: str = "",
    ) -> AuthorizationDecision:
        metadata = metadata or {}
        cmd = str(
            action.get("cmd") if isinstance(action, Mapping) else getattr(action, "cmd", "")
        ).lower()
        tag = str(metadata.get("tag", "")).lower()
        role = str(metadata.get("role", "")).lower()
        label_text = " ".join([
            str(metadata.get("accessible_name", "")),
            str(metadata.get("label", "")),
            str(metadata.get("visible_label", "")),
        ]).strip()
        context_container = str(metadata.get("context_container", "")).strip()
        item_context = str(metadata.get("item_context", "")).strip()
        landmark = str(metadata.get("landmark", "")).strip()
        in_modal = bool(metadata.get("in_modal", False))
        page_url = str(current_url or metadata.get("current_url") or "")
        context_text = " ".join([
            context_container,
            item_context,
            landmark,
            page_url,
            "modal" if in_modal else "",
        ])
        full_text = f"{cmd} {tag} {role} {label_text} {context_text}".lower()
        label_lower = label_text.lower()
        context_lower = context_text.lower()

        operation, resource_type = self._infer_operation_and_resource(
            cmd,
            label_text,
            context_text,
        )

        # Assertions are always read-only
        if cmd in {
            "assert_visible", "assert_text", "assert_url", "assert_attribute",
            "assert_count", "assert_value",
        }:
            return AuthorizationDecision(
                tier="read_only",
                legacy_risk="read_only",
                allowed=True,
                requires_approval=False,
                operation=cmd,
                resource_type="assertion",
                expected_impact="Verify observable browser state without mutating data",
                reason="Assertion commands are read-only",
            )

        destructive_resource_re = re.compile(
            r"\b(account|user|member|order|subscription|payment|card|record|"
            r"database|project|workspace|funds|invoice)\b",
            re.IGNORECASE,
        )
        destructive_cue_re = re.compile(
            r"\b(delete|destroy|erase|purge|terminate|revoke|pay|purchase|"
            r"place order|complete purchase|cancel order|cancel subscription|"
            r"wire|charge)\b",
            re.IGNORECASE,
        )
        remove_destructive_re = re.compile(
            r"\bremove\s+(?:account|user|member|order|record|payment|card|subscription)\b",
            re.IGNORECASE,
        )
        benign_ui_re = re.compile(
            r"\b(clear filter|clear filters|reset filter|reset filters|"
            r"clear search|reset|filter|sort|toggle|expand|collapse|"
            r"dropdown|tab|show|hide|dismiss|close)\b",
            re.IGNORECASE,
        )
        sensitive_cue_re = re.compile(
            r"\b(checkout|billing|payment|password|credential|secret|token|"
            r"api ?key|permission|role|admin|security|settings|profile|"
            r"account|transfer|publish|export|invite|approve)\b",
            re.IGNORECASE,
        )
        ordinary_cue_re = re.compile(
            r"\b(submit|create|save|update|send|logout|log out|login|log in|"
            r"sign in|sign out|register|add to cart|apply|confirm|checkout)\b",
            re.IGNORECASE,
        )

        tier: AuthorizationTier
        is_benign_ui = bool(benign_ui_re.search(label_lower)) and not (
            destructive_cue_re.search(label_lower)
            or remove_destructive_re.search(label_lower)
            or (
                ("remove" in label_lower or "cancel" in label_lower or "clear" in label_lower)
                and destructive_resource_re.search(f"{label_lower} {item_context.lower()}")
            )
        )

        # Evaluate 5-tier classification using action semantics + context, never keyword-only
        if (
            destructive_cue_re.search(label_lower)
            or remove_destructive_re.search(label_lower)
            or (
                re.search(r"\b(remove|cancel)\b", label_lower)
                and destructive_resource_re.search(f"{label_lower} {context_lower}")
            )
            or (
                re.search(r"\b(confirm|yes|ok|proceed|continue)\b", label_lower)
                and (
                    destructive_cue_re.search(context_lower)
                    or remove_destructive_re.search(context_lower)
                )
            )
        ):
            tier = "destructive_irreversible"
        elif is_benign_ui:
            tier = "reversible_ui"
        elif cmd in {"fill", "select"}:
            if destructive_cue_re.search(f"{label_lower} {context_lower}"):
                tier = "destructive_irreversible"
            elif ordinary_cue_re.search(label_lower):
                tier = "ordinary_state_changing"
            else:
                tier = "reversible_ui"
        elif (
            sensitive_cue_re.search(label_lower)
            or (
                re.search(r"\b(save|confirm|submit|update|apply|proceed)\b", label_lower)
                and (sensitive_cue_re.search(context_lower) or in_modal)
            )
        ):
            tier = "sensitive_state_changing"
        elif ordinary_cue_re.search(f"{label_lower} {context_container.lower()}"):
            tier = "ordinary_state_changing"
        elif re.search(r"\b(search|view)\b", label_lower) and not sensitive_cue_re.search(context_lower):
            tier = "read_only"
        elif cmd == "click" and tag == "a" and page_url:
            href = metadata.get("href")
            if href is not None and not isinstance(href, str):
                tier = "ordinary_state_changing"
            else:
                try:
                    self.validate_link_destination(page_url, href)
                except DomainNotAllowedError:
                    tier = "ordinary_state_changing"
                else:
                    tier = "read_only"
        else:
            tier = "ordinary_state_changing"

        legacy_risk = _TIER_TO_LEGACY_RISK[tier]

        if tier in {"read_only", "reversible_ui"}:
            return AuthorizationDecision(
                tier=tier,
                legacy_risk=legacy_risk,
                allowed=True,
                requires_approval=False,
                operation=operation,
                resource_type=resource_type,
                expected_impact=f"UI interaction ({tier}) on {label_text or tag or 'element'}",
                reason=f"Permitted {tier} action within workflow scope",
            )

        # State-changing and destructive tiers: match typed allowed_mutations when present
        allowed_mutations = list(workflow.allowed_mutations) if workflow is not None else []
        matched_mutation: AllowedMutation | None = None
        for mutation in allowed_mutations:
            op_match = mutation.operation.lower() in {"*", operation}
            res_match = mutation.resource_type.lower() in {"*", resource_type}
            scope_match = self._scope_matches(
                mutation.permitted_scope,
                page_url,
                context_container,
            )
            if op_match and res_match and scope_match:
                matched_mutation = mutation
                break

        impact = (
            f"{tier} {operation} on {resource_type}"
            f"{f' ({label_text})' if label_text else ''}"
        )

        if tier == "destructive_irreversible":
            if allowed_mutations and matched_mutation is None:
                return AuthorizationDecision(
                    tier=tier,
                    legacy_risk=legacy_risk,
                    allowed=False,
                    requires_approval=True,
                    operation=operation,
                    resource_type=resource_type,
                    expected_impact=impact,
                    reason=(
                        "Destructive action is not permitted by workflow allowed_mutations"
                    ),
                )
            # Guardrail #1: destructive_irreversible ALWAYS requires explicit human approval
            return AuthorizationDecision(
                tier=tier,
                legacy_risk=legacy_risk,
                allowed=True,
                requires_approval=True,
                operation=operation,
                resource_type=resource_type,
                expected_impact=impact,
                reason="Destructive/irreversible action requires explicit human approval",
                matched_mutation=matched_mutation,
            )

        if allowed_mutations:
            # Guardrail #1 strict mode: must match typed AllowedMutation in scope
            if matched_mutation is None:
                return AuthorizationDecision(
                    tier=tier,
                    legacy_risk=legacy_risk,
                    allowed=False,
                    requires_approval=True,
                    operation=operation,
                    resource_type=resource_type,
                    expected_impact=impact,
                    reason=(
                        f"{tier} action ({operation}/{resource_type}) is outside "
                        "workflow allowed_mutations scope"
                    ),
                )
            requires_approval = bool(matched_mutation.approval_required)
            return AuthorizationDecision(
                tier=tier,
                legacy_risk=legacy_risk,
                allowed=True,
                requires_approval=requires_approval,
                operation=operation,
                resource_type=resource_type,
                expected_impact=impact,
                reason=f"Authorized by workflow allowed_mutations ({matched_mutation.operation})",
                matched_mutation=matched_mutation,
            )

        # Guardrail #1 legacy mode (empty allowed_mutations): permit ordinary state-changing
        # aligned with trusted workflow goal; sensitive defaults to requiring approval.
        requires_approval = tier == "sensitive_state_changing"
        return AuthorizationDecision(
            tier=tier,
            legacy_risk=legacy_risk,
            allowed=True,
            requires_approval=requires_approval,
            operation=operation,
            resource_type=resource_type,
            expected_impact=impact,
            reason=(
                "Sensitive state-changing action requires human approval without "
                "explicit allowed_mutations authorization"
                if requires_approval
                else "Permitted ordinary state-changing action under legacy workflow scope"
            ),
        )

    def compute_action_hash(
        self,
        *,
        run_id: str,
        action: Mapping[str, Any],
        metadata: Mapping[str, Any] | None,
        page_url: str,
        risk_tier: str,
        locator_value: str | None = None,
    ) -> str:
        metadata = metadata or {}
        masked_params: dict[str, Any] = {}
        if action.get("value_ref"):
            masked_params["value_ref"] = str(action["value_ref"])
        if action.get("value") is not None:
            masked_params["value"] = str(self.redactor.redact(str(action["value"])))
        target = (
            locator_value
            or metadata.get("accessible_name")
            or metadata.get("label")
            or metadata.get("visible_label")
            or ""
        )
        canonical = {
            "run_id": str(run_id),
            "command": str(action.get("cmd") or ""),
            "element_id": int(action["id"]) if action.get("id") is not None else -1,
            "target": str(target),
            "page_url": str(page_url),
            "risk_tier": str(risk_tier),
            "masked_params": masked_params,
        }
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def is_valid_human_approver(approver_id: str | None) -> bool:
        if not isinstance(approver_id, str):
            return False
        normalized = approver_id.strip().lower()
        if not normalized:
            return False
        if normalized in _DISALLOWED_APPROVER_IDS:
            return False
        for prefix in ("llm", "agent", "model", "assistant", "system"):
            if (
                normalized.startswith(f"{prefix}:")
                or normalized.startswith(f"{prefix}-")
                or normalized.startswith(f"{prefix}_")
            ):
                return False
        return True

    def verify_approval_record(
        self,
        record: ApprovalRecord | Mapping[str, Any],
        *,
        expected_run_id: str,
        expected_action_hash: str,
    ) -> ApprovalRecord:
        validated = (
            record
            if isinstance(record, ApprovalRecord)
            else ApprovalRecord.model_validate(record)
        )
        if validated.run_id != expected_run_id:
            raise PolicyViolationError("Approval record run_id does not match pending run")
        if validated.action_hash != expected_action_hash:
            raise PolicyViolationError("Approval record action_hash does not match pending action")
        if not self.is_valid_human_approver(validated.approver_id):
            raise PromptInjectionError(
                "Approval rejected: approver_id cannot be empty or an LLM/agent identity"
            )
        if validated.decision != "approved":
            raise PolicyViolationError("Pending action was rejected by human reviewer")
        return validated

    def is_idempotent_retry_permitted(
        self,
        action: Any,
        metadata: Mapping[str, Any] | None = None,
        reconciliation_outcome: str | None = None,
    ) -> bool:
        if reconciliation_outcome != "CONFIRMED_NOT_EXECUTED":
            return False
        risk = self.classify_action(action, metadata)
        if risk == "destructive":
            return False
        if risk in {"read_only", "reversible_ui"}:
            return True
        return bool(self.allow_idempotent_state_changing_retry)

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
