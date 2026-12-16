from __future__ import annotations

import re
from urllib.parse import urlparse

from pydantic import ValidationError

from src.models.action_log import WorkflowExecutionLog
from src.models.ir import ContextHop, IRAssertion, IRLocator, IRStep, TestWorkflowIR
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


class IRBuilder:
    def build(
        self,
        execution_log: WorkflowExecutionLog,
        workflow: WorkflowInput | None = None,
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
            })
        except ValidationError as exc:
            raise IRBuildError(f"Verified log cannot be represented as TestWorkflowIR: {exc}") from exc


def build_test_workflow_ir(
    execution_log: WorkflowExecutionLog,
    workflow: WorkflowInput | None = None,
) -> TestWorkflowIR:
    return IRBuilder().build(execution_log, workflow)
