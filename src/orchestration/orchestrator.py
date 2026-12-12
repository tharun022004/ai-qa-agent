from __future__ import annotations

import asyncio
from typing import Any

from src.browser.locator_engine import LocatorEngine
from src.browser.snapshot_manager import SnapshotManager
from src.execution.action_logger import ActionLogger
from src.execution.completion_gate import CompletionGate
from src.execution.policy_engine import PolicyEngine
from src.execution.retry_manager import RetryManager
from src.execution.verifier import Verifier
from src.models.action_log import (
    LocatorMetadata,
    TokenTelemetry,
    WorkflowExecutionLog,
)
from src.models.llm_contract import LLMResponse
from src.models.workflow import WorkflowInput
from src.orchestration.llm_client import LLMClient


class Orchestrator:
    def __init__(
        self,
        browser: Any,
        snapshot_manager: SnapshotManager,
        locator_engine: LocatorEngine,
        policy_engine: PolicyEngine,
        verifier: Verifier,
        retry_manager: RetryManager,
        completion_gate: CompletionGate,
        action_logger: ActionLogger,
        llm_client: LLMClient,
        max_turns: int = 20,
    ) -> None:
        self.browser = browser
        self.snapshot_manager = snapshot_manager
        self.locator_engine = locator_engine
        self.policy_engine = policy_engine
        self.verifier = verifier
        self.retry_manager = retry_manager
        self.completion_gate = completion_gate
        self.action_logger = action_logger
        self.llm_client = llm_client
        self.max_turns = max_turns
        self._history: list[str] = []
        self._telemetry = TokenTelemetry()
        self._executed_step_ids: set[int] = set()
        self._passed_assertion_ids: set[int] = set()
        self._assertion_count = 0
        self._unresolved_errors = False
        self._need_human = False

    def _history_prompt(self) -> str:
        if not self._history:
            return ""
        return "\n".join(f"- {item}" for item in self._history[-5:])

    async def _refresh_snapshot(self) -> tuple[str, dict[str, Any], dict[str, Any]]:
        result = await self.browser.extract_dom_snapshot()
        if isinstance(result, tuple):
            snapshot_id, payload, prompt_data = result
        else:
            payload = result
            snapshot_id = payload["snapshot_id"]
            prompt_data = {"prompt": ""}
        return snapshot_id, payload, prompt_data

    async def _live_mutation_version(self) -> int:
        result = await self.browser.execute_script(
            "return window.__AI_QA_MUTATION_VERSION__ || 0;"
        )
        try:
            return int(result)
        except (TypeError, ValueError):
            return 0

    async def _pre_action_revalidate(
        self,
        snapshot_id: str,
        element_id: int,
    ) -> LocatorMetadata:
        locator = self.snapshot_manager.lookup(snapshot_id, element_id)
        metadata = self.snapshot_manager.get_element_metadata(snapshot_id, element_id)
        result = await self.browser.execute_script(
            "return (function(){"
            f"const e=document.evaluate({locator.value!r},document,null,"
            "XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;"
            "if(!e)return {count:0,visible:false,enabled:false,obstructed:false};"
            "const r=e.getBoundingClientRect();"
            "const pts=document.elementsFromPoint(r.left+r.width/2,r.top+r.height/2);"
            "const visible=!!r.width&&!!r.height&&getComputedStyle(e).visibility!=='hidden';"
            "const enabled=!e.disabled&&e.getAttribute('aria-disabled')!== 'true';"
            "const top=pts[0];"
            "const unobstructed=!!top&&(top===e||e.contains(top)||top.contains(e));"
            "let n=e.parentElement,context_container='';"
            "while(n){if(n.matches('form,section,[role=dialog],[aria-modal=true],main,nav')){"
            "context_container=n.tagName.toLowerCase()+(n.id?'#'+n.id:'');break;}n=n.parentElement;}"
            "let role=e.getAttribute('role')||'';"
            "if(!role){const tag=e.tagName.toLowerCase();"
            "if(tag==='button')role='button';"
            "else if(tag==='a'&&e.hasAttribute('href'))role='link';"
            "else if(tag==='select')role='combobox';"
            "else if(tag==='option')role='option';"
            "else if(tag==='input'){const type=(e.getAttribute('type')||'text').toLowerCase();"
            "role=type==='checkbox'?'checkbox':(type==='radio'?'radio':'textbox');}"
            "else if(tag==='textarea'||e.isContentEditable)role='textbox';}"
            "let name=e.getAttribute('aria-label')||'';"
            "if(!name&&e.labels&&e.labels.length){name=Array.from(e.labels).map(x=>x.textContent.trim()).join(' ');}"
            "if(!name)name=(e.textContent||'').trim().replace(/\\\\s+/g,' ').slice(0,200);"
            "return {count:1,visible,enabled,obstructed:!unobstructed,"
            "unobstructed,tag:e.tagName.toLowerCase(),role,"
            "accessible_name:name,"
            "context_container};})();"
        )
        live = result if isinstance(result, dict) else {}
        self.locator_engine.revalidate(locator, live, expected_semantics=metadata)
        return locator

    async def _after_transition_validate(self) -> None:
        current_url = await self.browser.get_current_url()
        self.policy_engine.validate_domain(current_url)

    async def _propose(
        self,
        prompt: str,
    ) -> tuple[LLMResponse, int, int]:
        result = await self.llm_client.propose(prompt)
        if hasattr(result, "response"):
            return result.response, int(result.input_tokens), int(result.output_tokens)
        if isinstance(result, tuple):
            response, usage = result
            if isinstance(usage, dict):
                return response, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
        if isinstance(result, LLMResponse):
            return result, 0, 0
        raise ValueError("LLMClient returned an unsupported result")

    async def run(self, workflow: WorkflowInput) -> WorkflowExecutionLog:
        execution_id = self.action_logger.execution_id
        status = "RUNNING"
        active_snapshot_id = ""
        try:
            self.action_logger.set_start_url(workflow.start_url)
            self.policy_engine.validate_start_url(workflow.start_url)
            await self.browser.start_session(execution_id)
            await self.browser.navigate(workflow.start_url)
            await self._after_transition_validate()

            active_snapshot_id, payload, prompt_data = await self._refresh_snapshot()

            for turn in range(self.max_turns):
                element_payload = self.snapshot_manager.format_llm_payload(
                    active_snapshot_id,
                    goal=workflow.steps[min(turn, len(workflow.steps) - 1)],
                    current_url=await self.browser.get_current_url(),
                    history_summary=self._history_prompt(),
                )
                allowed_refs = ", ".join(workflow.value_refs) or "none"
                prompt = (
                    f"{element_payload}\n"
                    f"AUTHORIZED_VALUE_REFS: {allowed_refs}\n"
                    "For fill or select actions, use only one of these exact names "
                    "as value_ref. Never return the referenced secret value."
                )
                if "<html" in prompt.lower() or "//@" in prompt:
                    raise ValueError("XPath or raw HTML reached the LLM boundary")

                response, input_tokens, output_tokens = await self._propose(prompt)
                self._telemetry = TokenTelemetry(
                    input_tokens=self._telemetry.input_tokens + input_tokens,
                    output_tokens=self._telemetry.output_tokens + output_tokens,
                    llm_calls=self._telemetry.llm_calls + 1,
                    retry_tokens=self._telemetry.retry_tokens,
                )
                self.policy_engine.validate_llm_response(
                    response,
                    active_snapshot_id,
                    allowed_value_refs=workflow.value_refs,
                )

                step_id = turn + 1
                for action in response.actions:
                    action_dict = action.model_dump()
                    element_id = int(action_dict["id"]) if "id" in action_dict else -1
                    metadata = None
                    locator = None
                    if element_id >= 0:
                        metadata = self.snapshot_manager.get_element_metadata(
                            active_snapshot_id,
                            element_id,
                        )
                        mutation_version = await self._live_mutation_version()
                        snapshot = self.snapshot_manager.get_snapshot(active_snapshot_id)
                        if mutation_version != snapshot["mutation_version"]:
                            self.snapshot_manager.invalidate_snapshot(
                                active_snapshot_id,
                                "significant DOM mutation",
                            )
                            active_snapshot_id, payload, prompt_data = await self._refresh_snapshot()
                            metadata = self.snapshot_manager.get_element_metadata(
                                active_snapshot_id,
                                element_id,
                            )
                        locator = await self._pre_action_revalidate(
                            active_snapshot_id,
                            element_id,
                        )

                    risk = self.policy_engine.classify_action(action_dict, metadata)
                    retry_count = 0
                    while True:
                        try:
                            cmd = action_dict["cmd"]
                            if cmd == "click":
                                interaction_result = await self.browser.click(
                                    "xpath",
                                    locator.value,
                                )
                            elif cmd == "fill":
                                secret = self.policy_engine.resolve_secret(
                                    action_dict["value_ref"]
                                )
                                interaction_result = await self.browser.fill(
                                    "xpath",
                                    locator.value,
                                    secret,
                                )
                            elif cmd == "select":
                                if action_dict.get("value_ref"):
                                    value = self.policy_engine.resolve_secret(
                                        action_dict["value_ref"]
                                    )
                                else:
                                    value = action_dict["value"]
                                interaction_result = await self.browser.execute_script(
                                    "return (function(xpath,value){"
                                    "const e=document.evaluate(xpath,document,null,"
                                    "XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;"
                                    "if(!e)return false;"
                                    "if(e.tagName.toLowerCase()==='select'){"
                                    "const option=Array.from(e.options).find(o=>o.value===value||o.textContent.trim()===value);"
                                    "if(!option)return false;e.value=option.value;"
                                    "}else{e.value=value;}"
                                    "e.dispatchEvent(new Event('change',{bubbles:true}));return true;"
                                    "})(arguments[0],arguments[1]);",
                                    [locator.value, value],
                                )
                            else:
                                interaction_result = "Assertion handled separately"

                            execution = await self.verifier.verify_execution(interaction_result)
                            if not execution.passed:
                                raise RuntimeError(execution.reason)
                            if locator is not None:
                                self.action_logger.record_step(
                                    step_id=step_id,
                                    snapshot_id=active_snapshot_id,
                                    page_url=await self.browser.get_current_url(),
                                    action=cmd,
                                    locator=locator,
                                    execution_status="success",
                                    verification_status="passed",
                                    retry_count=retry_count,
                                    value_ref=action_dict.get("value_ref"),
                                    value=(
                                        action_dict.get("value")
                                        if action_dict["cmd"] == "select"
                                        else None
                                    ),
                                )
                            self._executed_step_ids.add(step_id)
                            break
                        except Exception as exc:
                            dispatch_state = "never_dispatched" if retry_count == 0 else "confirmed_failed"
                            category = self.retry_manager.classify_error(exc)
                            decision = self.retry_manager.decide(
                                risk,
                                dispatch_state,
                                retry_count,
                                exc,
                                category,
                            )
                            if decision.allowed:
                                retry_count += 1
                                self._telemetry.retry_tokens += 1
                                self.snapshot_manager.invalidate_snapshot(
                                    active_snapshot_id,
                                    "retry DOM refresh",
                                )
                                active_snapshot_id, payload, prompt_data = await self._refresh_snapshot()
                                continue
                            self._unresolved_errors = True
                            if decision.escalation == "NEED_HUMAN":
                                self._need_human = True
                            if locator is not None:
                                self.action_logger.record_step(
                                    step_id=step_id,
                                    snapshot_id=active_snapshot_id,
                                    page_url=await self.browser.get_current_url(),
                                    action=action_dict["cmd"],
                                    locator=locator,
                                    execution_status="failure",
                                    verification_status="failed",
                                    retry_count=retry_count,
                                    error_category=category.value,
                                )
                            break

                for assertion_index, assertion in enumerate(response.assertions, start=1):
                    assertion_dict = assertion.model_dump()
                    cmd = assertion_dict["cmd"]
                    locator_value = None
                    assertion_locator = None
                    element_id = assertion_dict.get("id")
                    if element_id is not None:
                        assertion_locator = await self._pre_action_revalidate(
                            active_snapshot_id,
                            int(element_id),
                        )
                        locator_value = assertion_locator.value

                    assertion_record = {
                        "step_id": step_id,
                        "cmd": cmd,
                        "locator": locator_value,
                        "by": "xpath",
                        "attribute": assertion_dict.get("attribute"),
                        "operator": assertion_dict.get("operator", "equals"),
                        "expected": assertion_dict.get(
                            "expected",
                            False if assertion_dict.get("operator") == "not_visible" else True
                            if cmd == "assert_visible"
                            else "",
                        ),
                    }
                    result = await self.verifier.verify_assertion(assertion_record)
                    passed = result.passed
                    self._assertion_count += 1
                    self.action_logger.record_assertion({
                        "step_id": step_id,
                        "cmd": cmd,
                        "operator": assertion_record["operator"],
                        "expected": assertion_record["expected"],
                        "actual": result.actual,
                        "passed": passed,
                        "locator": assertion_locator,
                        "attribute": assertion_dict.get("attribute"),
                        "page_url": await self.browser.get_current_url(),
                    })
                    if passed:
                        self._passed_assertion_ids.add(self._assertion_count)
                        self._executed_step_ids.add(step_id)
                    else:
                        self._unresolved_errors = True

                await self._after_transition_validate()
                decision = self.completion_gate.evaluate(
                    response.proposed_status,
                    required_step_ids=range(1, len(workflow.steps) + 1),
                    executed_step_ids=self._executed_step_ids,
                    required_assertion_ids=set(range(1, len(workflow.expected_assertions) + 1)),
                    passed_assertion_ids=self._passed_assertion_ids,
                    unresolved_errors=self._unresolved_errors,
                    need_human=self._need_human,
                )

                self._history = [f"Turn {turn + 1}: {response.proposed_status}"]
                if decision.complete:
                    status = "COMPLETE"
                    break
                if decision.status in {"FAIL", "NEED_HUMAN"}:
                    status = decision.status
                    break
                self.snapshot_manager.invalidate_snapshot(
                    active_snapshot_id,
                    "new orchestration turn",
                )
                active_snapshot_id, payload, prompt_data = await self._refresh_snapshot()

            if status == "RUNNING":
                status = "FAIL"
        finally:
            self.action_logger.update_telemetry(self._telemetry)
            self.action_logger.save(status)
            await self.browser.close_session()

        return self.action_logger.build_log(status)
