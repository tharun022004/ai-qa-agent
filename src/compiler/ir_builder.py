from __future__ import annotations

import re
from urllib.parse import urlparse

from pydantic import ValidationError

from src.indexing.flow_registry import (
    FlowMatchCriteria,
    FlowRegistryDocument,
    FlowRegistryEntry,
    match_verified_flow,
)
from src.models.action_log import WorkflowExecutionLog
from src.models.ir import ContextHop, IRAssertion, IRLocator, IRReusedFlow, IRStep, TestWorkflowIR
from src.models.workflow import WorkflowInput


class IRBuildError(ValueError):
    pass


def _identifier(value: str, fallback: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", value)
    if not words:
        return fallback
    result = "".join(word[:1].upper() + word[1:] for word in words)
    if result[0].isdigit():
        result = "N" + result
    return result


def _page_name(url: str) -> str:
    parts = [part for part in urlparse(url).path.split("/") if part]
    return _identifier(parts[-1] if parts else "Home", "Home") + "Page"


_GENERIC_CLASS_SUFFIXES = ("Page", "Component", "Screen", "View", "Modal", "Helper", "Service", "Flow")
_GENERIC_WORKFLOW_TOKENS = frozenset({
    "get", "set", "run", "open", "close", "save", "init", "click", "submit",
    "reset", "clear", "load", "build", "render", "update", "delete", "create",
    "visible", "page", "screen", "state", "loaded", "created", "updated", "test",
    "displayed", "present", "true", "false", "field", "input", "box", "btn",
    "button", "enter", "type", "fill", "select", "verify", "check", "assert",
    "navigate", "tap", "press", "focus", "hover", "scroll", "wait",
})
_GENERIC_POSTCONDITION_TOKENS = _GENERIC_WORKFLOW_TOKENS | frozenset({
    "user", "account", "form", "result", "record", "item", "data", "info",
    "value", "status", "success", "successful", "valid",
})
_COMMON_IDENTITY_TOKENS = frozenset({
    "login", "auth", "home", "dashboard", "user", "account", "search",
    "list", "view", "form", "main", "index",
})
_CONFLICTING_DOMAIN_TOKENS = frozenset({
    "payment", "pay", "checkout", "billing", "refund", "cart", "invoice",
    "shipping", "settings", "profile", "transfer", "payout", "subscription",
    "order", "coupon", "promo",
})
_DOMAIN_FAMILY_SYNONYMS: dict[str, frozenset[str]] = {
    "payment": frozenset({"payment", "pay"}),
    "pay": frozenset({"payment", "pay"}),
}
_FAILURE_ASSERTION_TOKENS = frozenset({
    "invalid", "error", "failed", "failure", "locked", "denied", "rejected",
    "unauthorized", "forbidden", "expired",
})
_COMPLETED_OUTCOME_TOKENS = frozenset({
    "sent", "delivered", "dispatched", "submitted", "confirmed", "approved",
    "completed", "paid", "captured", "charged", "settled", "updated",
    "created", "saved", "deleted", "removed", "cancelled", "canceled",
    "revoked", "issued", "generated", "verified",
})
_OUTCOME_ACTION_TOKENS = _COMPLETED_OUTCOME_TOKENS | frozenset({
    "enabled", "disabled", "authenticated", "logged", "unlocked", "locked",
    "active", "queued",
})
_INCOMPLETE_OR_FORM_ASSERTION_TOKENS = frozenset({
    "pending", "queued", "awaiting", "processing", "in_progress", "draft",
    "unconfirmed", "unsent", "unpaid", "unapproved", "unverified", "unsubmitted",
    "incomplete", "form", "modal", "dialog", "prompt", "displayed",
})
_NEGATION_WORDS = frozenset({
    "not", "never", "no", "none", "nothing", "neither", "nor", "without", "non",
    "cannot", "cant", "failed", "fail", "fails", "unable", "denied", "rejected",
    "unconfirmed", "unsent", "unpaid", "unapproved", "unverified", "unsubmitted",
    "uncompleted", "incomplete", "unsuccessfully",
})
_POST_ADVERB_NEGATORS = frozenset({"unsuccessfully"})
_CLAUSE_BOUNDARY_PREPOSITIONS = frozenset({"with", "without"})
_OUTCOME_VERB_FORMS: dict[str, frozenset[str]] = {
    "sent": frozenset({"sent", "send", "sending", "unsent"}),
    "delivered": frozenset({"delivered", "deliver", "delivering"}),
    "dispatched": frozenset({"dispatched", "dispatch", "dispatching"}),
    "submitted": frozenset({"submitted", "submit", "submitting", "unsubmitted"}),
    "confirmed": frozenset({"confirmed", "confirm", "confirming", "unconfirmed"}),
    "approved": frozenset({"approved", "approve", "approving", "unapproved"}),
    "completed": frozenset({"completed", "complete", "completing", "uncompleted", "incomplete"}),
    "paid": frozenset({"paid", "pay", "paying", "unpaid"}),
    "captured": frozenset({"captured", "capture", "capturing"}),
    "charged": frozenset({"charged", "charge", "charging"}),
    "settled": frozenset({"settled", "settle", "settling"}),
    "updated": frozenset({"updated", "update", "updating"}),
    "created": frozenset({"created", "create", "creating"}),
    "saved": frozenset({"saved", "save", "saving"}),
    "deleted": frozenset({"deleted", "delete", "deleting"}),
    "removed": frozenset({"removed", "remove", "removing"}),
    "cancelled": frozenset({"cancelled", "canceled", "cancel", "cancelling", "canceling"}),
    "canceled": frozenset({"cancelled", "canceled", "cancel", "cancelling", "canceling"}),
    "revoked": frozenset({"revoked", "revoke", "revoking"}),
    "issued": frozenset({"issued", "issue", "issuing"}),
    "generated": frozenset({"generated", "generate", "generating"}),
    "verified": frozenset({"verified", "verify", "verifying", "unverified"}),
}
_PARAM_SYNONYMS: dict[str, frozenset[str]] = {
    "username": frozenset({"username", "user", "usr"}),
    "user": frozenset({"username", "user", "usr"}),
    "usr": frozenset({"username", "user", "usr"}),
    "password": frozenset({"password", "pass", "pwd", "passwd"}),
    "pass": frozenset({"password", "pass", "pwd", "passwd"}),
    "pwd": frozenset({"password", "pass", "pwd", "passwd"}),
    "passwd": frozenset({"password", "pass", "pwd", "passwd"}),
    "email": frozenset({"email", "mail", "emailaddress"}),
    "mail": frozenset({"email", "mail"}),
}


def _split_domain_tokens(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    return {
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9]+", spaced)
        if len(tok) >= 2 and tok.lower() not in _GENERIC_WORKFLOW_TOKENS
    }


def _split_postcondition_concepts(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    return {
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9]+", spaced)
        if len(tok) >= 2 and tok.lower() not in _GENERIC_POSTCONDITION_TOKENS
    }


def _expand_param_tokens(param_name: str) -> set[str]:
    base = _split_domain_tokens(param_name)
    expanded = set(base)
    for tok in base:
        expanded.update(_PARAM_SYNONYMS.get(tok, ()))
    return expanded


def _tokens_match_param(param_tokens: set[str], evidence_tokens: set[str]) -> bool:
    if param_tokens & evidence_tokens:
        return True
    for pt in param_tokens:
        if len(pt) < 4:
            continue
        for et in evidence_tokens:
            if len(et) >= 4 and (pt in et or et in pt):
                return True
    return False


def _match_inputs_one_to_one(
    required_inputs: list[str],
    slot_token_sets: list[set[str]],
) -> bool:
    if len(slot_token_sets) < len(required_inputs):
        return False
    param_token_list = [_expand_param_tokens(inp) for inp in required_inputs]
    # Bipartite matching (DFS augmenting path) so distinct inputs claim distinct executed slots
    match_to_slot: dict[int, int] = {}

    def _can_match(p_idx: int, seen_slots: set[int]) -> bool:
        p_tokens = param_token_list[p_idx]
        if not p_tokens:
            return False
        for s_idx, s_tokens in enumerate(slot_token_sets):
            if s_idx in seen_slots:
                continue
            if _tokens_match_param(p_tokens, s_tokens):
                seen_slots.add(s_idx)
                prev = match_to_slot.get(s_idx)
                if prev is None or _can_match(prev, seen_slots):
                    match_to_slot[s_idx] = p_idx
                    return True
        return False

    return all(_can_match(idx, set()) for idx in range(len(param_token_list)))


def _split_assertion_clauses(text: str) -> list[str]:
    """Split an assertion string into atomic clauses for scoped negation evaluation."""
    if not text:
        return []
    parts = re.split(
        r"[.;!?\n(),:]+|\s+\b(?:and|but|however|although|though|yet|while|whereas)\b\s+",
        text,
        flags=re.IGNORECASE,
    )
    return [part.strip() for part in parts if part and part.strip()]


def _clause_word_tokens(clause: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", clause or "")
    return [
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?", spaced)
    ]


def _is_negator_token(word: str) -> bool:
    return word in _NEGATION_WORDS or word.endswith("n't")


def _clause_negation_scope(
    clause: str,
) -> tuple[bool, set[str]]:
    """Determine positive vs negated words within an atomic clause.

    Returns (clause_has_negation, negated_words).
    Pre-verbal/pre-nominal negators scope forward until a trailing 'with ...' adjunct;
    post-verbal negation adverbs (e.g. 'unsuccessfully') negate the whole clause predicate.
    """
    words = _clause_word_tokens(clause)
    if not words:
        return False, set()
    if any(w in _POST_ADVERB_NEGATORS for w in words):
        return True, set(words)

    neg_indices = [idx for idx, w in enumerate(words) if _is_negator_token(w)]
    if not neg_indices:
        return False, set()

    first_neg = neg_indices[0]
    negated_words = set(words[first_neg:])
    # If the negator sits inside a trailing adjunct ("with no discount"), words before "with"
    # remain positive; otherwise the clause's primary predicate is negated.
    if first_neg >= 2 and words[first_neg - 1] in _CLAUSE_BOUNDARY_PREPOSITIONS:
        return False, negated_words
    if first_neg >= 1 and words[first_neg] == "without":
        return False, negated_words
    return True, set(words)


def _postcondition_supported_by_texts(
    cond: str,
    assertion_texts: list[str],
    extra_concepts_by_text: list[set[str]] | None = None,
) -> bool:
    """Check whether positive assertion clauses support cond without any negated outcome."""
    cond_concepts = _split_postcondition_concepts(cond)
    if not cond_concepts:
        return False
    cond_raw_words = set(_clause_word_tokens(cond))
    cond_expects_negative = bool(cond_raw_words & _NEGATION_WORDS)
    cond_outcomes = cond_concepts & _OUTCOME_ACTION_TOKENS
    cond_entities = cond_concepts - _OUTCOME_ACTION_TOKENS

    outcome_match_words: set[str] = set()
    for out_tok in cond_outcomes:
        outcome_match_words.update(_OUTCOME_VERB_FORMS.get(out_tok, frozenset({out_tok})))

    positive_concepts: set[str] = set()
    positive_raw_words: set[str] = set()

    for idx, text in enumerate(assertion_texts):
        if extra_concepts_by_text and idx < len(extra_concepts_by_text):
            positive_concepts.update(extra_concepts_by_text[idx])
        clauses = _split_assertion_clauses(text)
        for clause in clauses:
            clause_concepts = _split_postcondition_concepts(clause)
            clause_words = set(_clause_word_tokens(clause))
            predicate_negated, negated_words = _clause_negation_scope(clause)

            if not cond_expects_negative and negated_words:
                neg_hits_outcome = bool(negated_words & outcome_match_words)
                neg_hits_entity = (
                    True if not cond_entities else bool((negated_words | clause_concepts) & cond_entities)
                )
                # Explicit negated outcome matching this postcondition's entity+outcome contradicts it
                if cond_outcomes and neg_hits_outcome and neg_hits_entity:
                    return False
                # Negative predicate touching entities + action/incomplete stems contradicts non-outcome or outcome cond
                if predicate_negated and cond_entities:
                    if not cond_outcomes and (cond_entities <= (clause_concepts | clause_words)):
                        return False
                    if cond_outcomes and (clause_concepts & cond_entities) and (negated_words & _NEGATION_WORDS or any(w.endswith("n't") for w in negated_words)):
                        # e.g. "Payment was unable to complete" (no 'confirmed' word, yet negates Payment predicate)
                        if clause_words & (outcome_match_words | {"complete", "completed", "process", "succeed", "finish"}):
                            return False

            if predicate_negated and not cond_expects_negative:
                continue

            # Exclude words appearing inside a trailing negated adjunct ("with no discount")
            allowed_concepts = {
                tok for tok in clause_concepts
                if tok not in negated_words or cond_expects_negative
            }
            positive_concepts.update(allowed_concepts)
            positive_raw_words.update(w for w in clause_words if w not in negated_words or cond_expects_negative)

    return _postcondition_supported_by_tokens(cond_concepts, positive_concepts, positive_raw_words)


def _postcondition_supported_by_tokens(
    cond_concepts: set[str],
    assert_concepts: set[str],
    assert_raw_words: set[str],
) -> bool:
    if not cond_concepts:
        return False
    cond_outcomes = cond_concepts & _OUTCOME_ACTION_TOKENS
    cond_entities = cond_concepts - _OUTCOME_ACTION_TOKENS

    # 1) Required business entities must be established
    if cond_entities:
        matched_entities = len(cond_entities & assert_concepts)
        if len(cond_entities) <= 3:
            if matched_entities < len(cond_entities):
                return False
        else:
            required_entities = max(3, (len(cond_entities) * 3 + 3) // 4)
            if matched_entities < required_entities:
                return False

    # 2) Required completion / outcome concepts must be established explicitly
    if cond_outcomes:
        if not (cond_outcomes <= assert_concepts):
            return False
        if cond_outcomes & _COMPLETED_OUTCOME_TOKENS:
            incomplete_markers = (assert_raw_words & _INCOMPLETE_OR_FORM_ASSERTION_TOKENS) - cond_concepts
            if incomplete_markers:
                return False

    return True


def _check_flow_binding_relevance(
    entry: FlowRegistryEntry,
    log: WorkflowExecutionLog,
    workflow: WorkflowInput | None,
    pages: list[str],
    refs: set[str],
) -> tuple[bool, str]:
    """Conservatively verify a candidate flow is grounded in actual execution and workflow evidence."""
    route_sources = [
        urlparse(log.start_url or "").path,
        *(urlparse(step.page_url).path for step in log.steps),
        *(urlparse(a.page_url or "").path for a in log.assertions),
    ]
    if workflow is not None:
        route_sources.append(urlparse(workflow.start_url).path)

    route_tokens: set[str] = set()
    for src in route_sources:
        route_tokens.update(_split_domain_tokens(src))
    for page_name in pages:
        stem = page_name[:-4] if page_name.endswith("Page") and len(page_name) > 4 else page_name
        route_tokens.update(_split_domain_tokens(stem))

    spec_sources = [log.test_name]
    if workflow is not None:
        spec_sources.extend([workflow.test_name, *workflow.steps, *workflow.expected_assertions])
    spec_tokens: set[str] = set()
    for src in spec_sources:
        spec_tokens.update(_split_domain_tokens(src))

    class_stem = entry.class_name
    for suffix in _GENERIC_CLASS_SUFFIXES:
        if class_stem.endswith(suffix) and len(class_stem) > len(suffix):
            class_stem = class_stem[: -len(suffix)]
            break
    flow_identity_tokens = _split_domain_tokens(class_stem) | _split_domain_tokens(entry.method_name)

    flow_domain_tokens = set(flow_identity_tokens)
    for cond in (*entry.postconditions, *entry.side_effects, *entry.preconditions):
        flow_domain_tokens.update(_split_domain_tokens(cond))
    expanded_flow_domain = set(flow_domain_tokens)
    for tok in flow_domain_tokens:
        expanded_flow_domain.update(_DOMAIN_FAMILY_SYNONYMS.get(tok, ()))

    # 1) Candidate identity must match observed route/URL evidence (not test_name alone)
    route_overlap = flow_identity_tokens & route_tokens
    if not route_overlap:
        return False, "flow_identity_not_grounded_in_routes"

    if len(route_overlap) == 1 and route_overlap.issubset(_COMMON_IDENTITY_TOKENS):
        if not (flow_identity_tokens & spec_tokens):
            return False, "single_common_identity_token_lacks_spec_corroboration"

    # Collect business-domain conflict tokens across routes, test names, assertions, and workflow steps
    conflict_scan_texts = [
        log.test_name,
        *(step.locator.value for step in log.steps),
        *(str(a.expected) for a in log.assertions),
    ]
    if workflow is not None:
        conflict_scan_texts.extend([
            workflow.test_name,
            *workflow.steps,
            *workflow.expected_assertions,
        ])
    observed_domain_tokens = set(route_tokens)
    for txt in conflict_scan_texts:
        observed_domain_tokens.update(_split_domain_tokens(txt))

    observed_domain_conflicts = (observed_domain_tokens & _CONFLICTING_DOMAIN_TOKENS) - expanded_flow_domain
    if observed_domain_conflicts:
        return False, "conflicting_domain_evidence_in_workflow"

    # 2) Input contract MUST be satisfied by actual verified/successful execution steps only
    executed_input_steps = [
        step for step in log.steps
        if (
            step.execution_status == "success"
            and step.verification_status == "passed"
            and not step.error_category
            and step.action in {"fill", "select"}
            and (step.value_ref is not None or step.value is not None)
        )
    ]
    if not entry.inputs:
        if executed_input_steps or refs:
            return False, "zero_input_flow_incompatible_with_workflow_inputs"
    else:
        required_param_token_sets = [_expand_param_tokens(inp) for inp in entry.inputs]
        slot_token_sets: list[set[str]] = []
        for step in executed_input_steps:
            tokens: set[str] = set()
            if step.value_ref:
                # Secret ref name is the authoritative parameter identity; never expand from combined workflow text
                tokens.update(_split_domain_tokens(step.value_ref))
            else:
                # Ordinary non-secret input: identify via locator attributes and optional single-input step corroboration
                tokens.update(_split_domain_tokens(step.locator.value))
                if workflow is not None and tokens:
                    for wf_step in workflow.steps:
                        wf_toks = _split_domain_tokens(wf_step)
                        if not (wf_toks & tokens):
                            continue
                        # Reject multi-parameter combined workflow descriptions (e.g. "Fill username and password")
                        # from injecting unrelated parameter identities into a single execution slot.
                        matched_req_params = [
                            idx for idx, p_toks in enumerate(required_param_token_sets)
                            if _tokens_match_param(p_toks, wf_toks)
                        ]
                        if len(matched_req_params) <= 1:
                            tokens.update(wf_toks)
            slot_token_sets.append(tokens)

        if not _match_inputs_one_to_one(entry.inputs, slot_token_sets):
            return False, "incomplete_or_unexecuted_workflow_inputs"

    # 3) Conservative postcondition & assertion compatibility (no single generic token overlap or negated outcome)
    log_assert_texts: list[str] = []
    log_extra_url_concepts: list[set[str]] = []
    log_raw_assert_words: set[str] = set()
    for assertion in log.assertions:
        text = str(assertion.expected)
        log_assert_texts.append(text)
        url_concepts = _split_postcondition_concepts(urlparse(text).path) if assertion.cmd == "assert_url" else set()
        log_extra_url_concepts.append(url_concepts)
        log_raw_assert_words.update(w.lower() for w in re.findall(r"[A-Za-z0-9]+", text))

    wf_assert_texts: list[str] = []
    wf_raw_assert_words: set[str] = set()
    if workflow is not None and workflow.expected_assertions:
        for item in workflow.expected_assertions:
            wf_assert_texts.append(item)
            wf_raw_assert_words.update(w.lower() for w in re.findall(r"[A-Za-z0-9]+", item))

    all_post_concepts: set[str] = set()
    for cond in entry.postconditions:
        all_post_concepts.update(_split_postcondition_concepts(cond))

    failure_markers = (log_raw_assert_words | wf_raw_assert_words) & _FAILURE_ASSERTION_TOKENS
    if failure_markers and not (failure_markers & all_post_concepts):
        return False, "assertion_failure_outcome_contradicts_flow_postconditions"

    if entry.postconditions:
        for cond in entry.postconditions:
            if not _postcondition_supported_by_texts(cond, log_assert_texts, log_extra_url_concepts):
                return False, "flow_postconditions_unrelated_to_log_assertions"
            if workflow is not None and workflow.expected_assertions:
                if not _postcondition_supported_by_texts(cond, wf_assert_texts):
                    return False, "flow_postconditions_unrelated_to_workflow_assertions"

    return True, "matched"


class IRBuilder:
    def build(
        self,
        execution_log: WorkflowExecutionLog,
        workflow: WorkflowInput | None = None,
        *,
        flow_registry: FlowRegistryDocument | None = None,
        flow_criteria: FlowMatchCriteria | None = None,
    ) -> TestWorkflowIR:
        log = WorkflowExecutionLog.model_validate(execution_log.model_dump())
        if log.status != "COMPLETE":
            raise IRBuildError("Only COMPLETE workflow logs can be compiled")
        if not log.steps:
            raise IRBuildError("Execution log has no verified action steps")
        if any(
            step.execution_status != "success"
            or step.verification_status != "passed"
            or step.error_category
            for step in log.steps
        ):
            raise IRBuildError("Execution log contains unresolved or unverified actions")
        if not log.assertions:
            raise IRBuildError("Execution log has no mandatory verified assertions")
        if any(not assertion.passed for assertion in log.assertions):
            raise IRBuildError("Execution log contains failed assertions")
        if workflow and len(log.assertions) < len(workflow.expected_assertions):
            raise IRBuildError("Execution log is missing required workflow assertions")

        start_url = log.start_url or log.steps[0].page_url
        refs_from_workflow = workflow.value_refs if workflow else []
        page_by_step_id = {
            step.step_id: _page_name(step.page_url)
            for step in log.steps
        }
        def _chain_key(chain: list[ContextHop]) -> tuple[tuple[str, str, str], ...]:
            return tuple((hop.type, hop.strategy, hop.locator) for hop in chain)

        selector_pages: dict[tuple[str, str, tuple[tuple[str, str, str], ...]], set[str]] = {}
        for step in log.steps:
            selector_pages.setdefault(
                (step.locator.type, step.locator.value, _chain_key(step.context_chain)),
                set(),
            ).add(_page_name(step.page_url))
        for assertion in log.assertions:
            if assertion.locator is None:
                continue
            page = (
                _page_name(assertion.page_url)
                if assertion.page_url
                else page_by_step_id.get(assertion.step_id, _page_name(start_url))
            )
            selector_pages.setdefault(
                (
                    assertion.locator.type,
                    assertion.locator.value,
                    _chain_key(assertion.context_chain),
                ),
                set(),
            ).add(page)
        shared_selectors = {
            selector
            for selector, pages_for_selector in selector_pages.items()
            if len(pages_for_selector) > 1
        }

        locator_by_selector: dict[
            tuple[str, str, str, tuple[tuple[str, str, str], ...]], IRLocator
        ] = {}
        ir_steps: list[IRStep] = []
        ir_locators: list[IRLocator] = []

        def register_locator(
            page: str,
            locator_type: str,
            locator_value: str,
            context_chain: list[ContextHop],
        ) -> IRLocator:
            chain_key = _chain_key(context_chain)
            selector = (locator_type, locator_value, chain_key)
            component = "SharedUiComponent" if selector in shared_selectors else None
            owner = component or page
            selector_key = (owner, locator_type, locator_value, chain_key)
            locator = locator_by_selector.get(selector_key)
            if locator is None:
                locator = IRLocator(
                    locator_ref=f"element_{len(locator_by_selector) + 1}",
                    page=page,
                    component=component,
                    type=locator_type,
                    value=locator_value,
                    context_chain=list(context_chain),
                )
                locator_by_selector[selector_key] = locator
                ir_locators.append(locator)
            return locator

        for step in log.steps:
            if not step.locator.value:
                raise IRBuildError(f"Step {step.step_id} has no verified locator")
            page = _page_name(step.page_url)
            locator = register_locator(
                page,
                step.locator.type,
                step.locator.value,
                step.context_chain,
            )
            ir_steps.append(
                IRStep(
                    step_id=step.step_id,
                    page=page,
                    component=locator.component,
                    action=step.action,
                    locator_ref=locator.locator_ref,
                    value_ref=step.value_ref,
                    value=step.value,
                    context_chain=list(step.context_chain),
                )
            )

        ir_assertions: list[IRAssertion] = []
        for assertion in log.assertions:
            page_url = assertion.page_url
            page = _page_name(page_url) if page_url else page_by_step_id.get(
                assertion.step_id,
                _page_name(start_url),
            )
            locator_ref = assertion.locator_ref
            assertion_component = None
            if assertion.locator is not None:
                locator = register_locator(
                    page,
                    assertion.locator.type,
                    assertion.locator.value,
                    assertion.context_chain,
                )
                locator_ref = locator.locator_ref
                assertion_component = locator.component
            if assertion.cmd != "assert_url" and locator_ref is None:
                raise IRBuildError(
                    f"Assertion {assertion.cmd} is missing a verified locator"
                )
            if locator_ref is not None:
                referenced_locator = next(
                    (
                        locator
                        for locator in ir_locators
                        if locator.locator_ref == locator_ref
                    ),
                    None,
                )
                if referenced_locator is None:
                    raise IRBuildError(
                        f"Assertion references unknown locator_ref {locator_ref!r}"
                    )
                assertion_component = referenced_locator.component
            ir_assertions.append(
                IRAssertion(
                    step_id=assertion.step_id,
                    page=page,
                    component=assertion_component,
                    cmd=assertion.cmd,
                    locator_ref=locator_ref,
                    attribute=assertion.attribute,
                    operator=assertion.operator,
                    expected=assertion.expected,
                    context_chain=list(assertion.context_chain),
                )
            )

        refs = set(refs_from_workflow)
        refs.update(step.value_ref for step in log.steps if step.value_ref)
        if any(not re.fullmatch(r"[A-Z][A-Z0-9_]*", ref) for ref in refs):
            raise IRBuildError("Secret references must be environment variable names")

        assertion_pages = [assertion.page for assertion in ir_assertions]
        pages = list(dict.fromkeys([
            _page_name(start_url),
            *page_by_step_id.values(),
            *assertion_pages,
        ]))
        components = list(dict.fromkeys(
            locator.component
            for locator in ir_locators
            if locator.component is not None
        ))
        reused_flows: list[IRReusedFlow] = []
        if flow_registry is not None and flow_criteria is not None:
            match_result = match_verified_flow(flow_registry, flow_criteria)
            if match_result.status == "matched" and match_result.entry is not None:
                matched = match_result.entry
                is_relevant, _ = _check_flow_binding_relevance(
                    matched,
                    log,
                    workflow,
                    pages,
                    refs,
                )
                if is_relevant:
                    reused_flows.append(
                        IRReusedFlow(
                            flow_id=matched.flow_id,
                            fqcn=matched.fqcn,
                            module_root=matched.module_root,
                            source_root=matched.source_root,
                            method_name=matched.method_name,
                            signature=matched.signature,
                            source_file=matched.source_file,
                            source_sha256=matched.source_sha256,
                            preconditions=list(matched.preconditions),
                            inputs=list(matched.inputs),
                            postconditions=list(matched.postconditions),
                            side_effects=list(matched.side_effects),
                            required_auth_state=matched.required_auth_state,
                            binding_mode="compile_time_metadata",
                            executable=False,
                        )
                    )
        try:
            return TestWorkflowIR.model_validate({
                "test_name": log.test_name,
                "start_url": start_url,
                "preconditions": [],
                "teardown": ["quit_webdriver"],
                "pages": pages,
                "components": components,
                "locators": ir_locators,
                "steps": ir_steps,
                "assertions": ir_assertions,
                "environment_secret_refs": sorted(refs),
                "reused_flows": reused_flows,
            })
        except ValidationError as exc:
            raise IRBuildError(f"Verified log cannot be represented as TestWorkflowIR: {exc}") from exc


def build_test_workflow_ir(
    execution_log: WorkflowExecutionLog,
    workflow: WorkflowInput | None = None,
    *,
    flow_registry: FlowRegistryDocument | None = None,
    flow_criteria: FlowMatchCriteria | None = None,
) -> TestWorkflowIR:
    return IRBuilder().build(
        execution_log,
        workflow,
        flow_registry=flow_registry,
        flow_criteria=flow_criteria,
    )
