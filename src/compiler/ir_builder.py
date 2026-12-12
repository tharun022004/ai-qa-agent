from __future__ import annotations

import re
from urllib.parse import urlparse

from pydantic import ValidationError

from src.models.action_log import WorkflowExecutionLog
from src.models.ir import IRAssertion, IRLocator, IRStep, TestWorkflowIR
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

        start_url = workflow.start_url if workflow else log.steps[0].page_url
        refs_from_workflow = workflow.value_refs if workflow else []
        locator_by_selector: dict[tuple[str, str, str], IRLocator] = {}
        page_by_step_id: dict[int, str] = {}
        ir_steps: list[IRStep] = []
        ir_locators: list[IRLocator] = []

        for step in log.steps:
            if not step.locator.value:
                raise IRBuildError(f"Step {step.step_id} has no verified locator")
            page = _page_name(step.page_url)
            page_by_step_id[step.step_id] = page
            selector_key = (page, step.locator.type, step.locator.value)
            locator = locator_by_selector.get(selector_key)
            if locator is None:
                ref = f"element_{len(locator_by_selector) + 1}"
                locator = IRLocator(
                    locator_ref=ref,
                    page=page,
                    component="SharedUiComponent",
                    type=step.locator.type,
                    value=step.locator.value,
                )
                locator_by_selector[selector_key] = locator
                ir_locators.append(locator)
            ir_steps.append(
                IRStep(
                    step_id=step.step_id,
                    page=page,
                    component=locator.component,
                    action=step.action,
                    locator_ref=locator.locator_ref,
                    value_ref=step.value_ref,
                    value=step.value,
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
            if assertion.locator is not None:
                selector_key = (
                    page,
                    assertion.locator.type,
                    assertion.locator.value,
                )
                locator = locator_by_selector.get(selector_key)
                if locator is None:
                    locator = IRLocator(
                        locator_ref=f"element_{len(locator_by_selector) + 1}",
                        page=page,
                        component="SharedUiComponent",
                        type=assertion.locator.type,
                        value=assertion.locator.value,
                    )
                    locator_by_selector[selector_key] = locator
                    ir_locators.append(locator)
                locator_ref = locator.locator_ref
            if assertion.cmd != "assert_url" and locator_ref is None:
                raise IRBuildError(
                    f"Assertion {assertion.cmd} is missing a verified locator"
                )
            if locator_ref is not None and locator_ref not in {
                locator.locator_ref for locator in ir_locators
            }:
                raise IRBuildError(
                    f"Assertion references unknown locator_ref {locator_ref!r}"
                )
            ir_assertions.append(
                IRAssertion(
                    step_id=assertion.step_id,
                    page=page,
                    component="SharedUiComponent" if locator_ref else None,
                    cmd=assertion.cmd,
                    locator_ref=locator_ref,
                    attribute=assertion.attribute,
                    operator=assertion.operator,
                    expected=assertion.expected,
                )
            )

        refs = set(refs_from_workflow)
        refs.update(step.value_ref for step in log.steps if step.value_ref)
        if any(not re.fullmatch(r"[A-Z][A-Z0-9_]*", ref) for ref in refs):
            raise IRBuildError("Secret references must be environment variable names")

        pages = list(dict.fromkeys([_page_name(start_url), *page_by_step_id.values()]))
        try:
            return TestWorkflowIR.model_validate({
                "test_name": log.test_name,
                "start_url": start_url,
                "preconditions": [],
                "teardown": ["quit_webdriver"],
                "pages": pages,
                "components": ["SharedUiComponent"] if ir_locators else [],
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
