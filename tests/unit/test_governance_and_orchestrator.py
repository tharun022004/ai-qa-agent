import os
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.execution.action_logger import ActionLogger
from src.execution.completion_gate import CompletionGate
from src.execution.policy_engine import (
    DomainNotAllowedError,
    PolicyEngine,
    PromptInjectionError,
    SecretResolutionError,
    SecretRedactor,
)
from src.execution.retry_manager import (
    ErrorCategory,
    RetryManager,
)
from src.execution.verifier import Verifier
from src.browser.locator_engine import ObstructedElementError
from src.models.action_log import LocatorMetadata, TokenTelemetry
from src.models.llm_contract import LLMResponse
from src.models.workflow import WorkflowInput
from src.browser.locator_engine import LocatorEngine
from src.browser.snapshot_manager import SnapshotManager
from src.execution.retry_manager import RetryManager
from src.execution.verifier import Verifier
from src.orchestration.llm_client import LLMResult
from src.orchestration.orchestrator import Orchestrator


def test_domain_allowlist_blocks_external_navigation():
    engine = PolicyEngine()

    assert engine.validate_domain("https://staging.example.com/orders") == "https://staging.example.com/orders"
    with pytest.raises(DomainNotAllowedError):
        engine.validate_domain("https://evil.example.com/orders")


def test_prompt_injected_external_navigation_is_blocked():
    engine = PolicyEngine()
    response = LLMResponse.model_validate({
        "snapshot_id": "page_001",
        "proposed_status": "CONTINUE",
        "actions": [{"cmd": "click", "id": 0}],
    })

    assert engine.validate_llm_response(response, "page_001") == response
    with pytest.raises(DomainNotAllowedError):
        engine.validate_domain("javascript://evil.example.com")


def test_llm_cannot_use_value_refs_outside_workflow_scope():
    engine = PolicyEngine()
    response = LLMResponse.model_validate({
        "snapshot_id": "page_001",
        "proposed_status": "CONTINUE",
        "actions": [{"cmd": "fill", "id": 0, "value_ref": "OTHER_SECRET"}],
    })

    with pytest.raises(PromptInjectionError, match="not authorized"):
        engine.validate_llm_response(
            response,
            "page_001",
            allowed_value_refs=["QA_PORTAL_PASSWORD"],
        )


def test_secret_resolution_and_redaction():
    os.environ["PHASE4_TEST_SECRET"] = "s3cr3t-value"
    engine = PolicyEngine()

    resolved = engine.resolve_secret("PHASE4_TEST_SECRET")
    assert resolved == "s3cr3t-value"
    assert engine.redactor.redact("password=s3cr3t-value") == "password=[REDACTED]"
    with pytest.raises(SecretResolutionError):
        engine.resolve_secret("NOT_CONFIGURED_SECRET")
    os.environ.pop("PHASE4_TEST_SECRET")


def test_secret_redactor_masks_all_registered_values():
    redactor = SecretRedactor(["top-secret"])
    assert redactor.redact("prompt top-secret and exception top-secret") == "prompt [REDACTED] and exception [REDACTED]"
    assert redactor.redact({"value": "top-secret"}) == {"value": "[REDACTED]"}


def test_xpath_and_html_prompt_injection_are_blocked():
    engine = PolicyEngine()
    with pytest.raises(PromptInjectionError):
        engine.wrap_untrusted_dom("<html><body>secret</body></html>")
    with pytest.raises(PromptInjectionError):
        engine.wrap_untrusted_dom("//*[@id='email']")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Delete account", "destructive"),
        ("Submit order", "state_changing"),
        ("Save profile", "state_changing"),
        ("Toggle pending filter", "reversible_ui"),
        ("Search results", "read_only"),
    ],
)
def test_deterministic_risk_classification(text, expected):
    engine = PolicyEngine()
    action = {"cmd": "click", "id": 0}
    metadata = {"tag": "button", "role": "button", "accessible_name": text}

    assert engine.classify_action(action, metadata) == expected


@pytest.mark.parametrize("risk", ["state_changing", "destructive"])
def test_risk_blocks_automatic_retry(risk):
    manager = RetryManager(max_retries=3)
    decision = manager.decide(risk, "confirmed_failed", 0, "stale element")
    assert not decision.allowed
    assert decision.escalation in {"FAIL", "NEED_HUMAN"}


def test_unknown_outcome_blocks_retry():
    manager = RetryManager()
    decision = manager.decide("reversible_ui", "unknown_outcome", 0, "timeout")
    assert not decision.allowed
    assert decision.escalation == "NEED_HUMAN"


def test_bounded_safe_retry_recovers_stale_read_only():
    manager = RetryManager(max_retries=2)
    decision = manager.decide(
        "read_only",
        "confirmed_failed",
        0,
        category=ErrorCategory.STALE_ELEMENT,
    )
    assert decision.allowed
    assert manager.decide(
        "read_only",
        "confirmed_failed",
        2,
        category=ErrorCategory.STALE_ELEMENT,
    ).allowed is False


class MockBrowser:
    def __init__(self):
        self.values = {}

    async def execute_script(self, script, args=None):
        if "snapshotLength" in script:
            return 3
        if "?.value" in script:
            return "pending"
        return self.values.get("visible", True)

    async def get_current_url(self):
        return self.values.get("url", "https://staging.example.com/orders")

    async def get_element_text(self, by, value, timeout_ms=None):
        return self.values.get("text", "Pending")

    async def get_element_attribute(self, by, value, attribute, timeout_ms=None):
        return self.values.get("attribute", "enabled")


@pytest.mark.asyncio
async def test_two_level_execution_and_assertion_verification():
    browser = MockBrowser()
    verifier = Verifier(browser)

    execution = await verifier.verify_execution("Element clicked")
    assert execution.passed

    text_result = await verifier.verify_assertion({
        "cmd": "assert_text",
        "locator": "//*[@id='status']",
        "operator": "contains",
        "expected": "Pending",
    })
    assert text_result.passed


@pytest.mark.parametrize(
    "actual,operator,expected,passed",
    [
        ("Pending", "equals", "Pending", True),
        ("Pending order", "contains", "Pending", True),
        (3, "gte", 1, True),
        (1, "lte", 3, True),
        ("ORD-123", "regex", r"ORD-\d+", True),
        (False, "not_visible", None, True),
        ("Done", "equals", "Pending", False),
    ],
)
def test_explicit_assertion_operators(actual, operator, expected, passed):
    assert Verifier.evaluate_operator(actual, operator, expected) is passed


def test_completion_gate_rejects_premature_done():
    gate = CompletionGate()
    decision = gate.evaluate(
        "PROPOSE_DONE",
        required_step_ids={1, 2},
        executed_step_ids={1},
        required_assertion_ids={1, 2},
        passed_assertion_ids={1},
    )
    assert not decision.complete
    assert decision.status == "CONTINUE"


def test_completion_gate_authorizes_complete_only_when_all_pass():
    gate = CompletionGate()
    decision = gate.evaluate(
        "PROPOSE_DONE",
        required_step_ids={1},
        executed_step_ids={1},
        required_assertion_ids={1},
        passed_assertion_ids={1},
        unresolved_errors=False,
        need_human=False,
    )
    assert decision.complete
    assert decision.status == "COMPLETE"


def test_action_logger_saves_redacted_valid_log(tmp_path):
    redactor = SecretRedactor(["s3cr3t-value"])
    logger = ActionLogger(
        execution_id="exec_1",
        test_name="login",
        output_path=tmp_path / "action_log.json",
        workflow_id="workflow_1",
        redactor=redactor,
    )
    locator = LocatorMetadata(
        type="xpath",
        value="//*[@id='submit']",
        stability_score="HIGH",
        rule_tier=3,
    )
    logger.record_step(
        1,
        "page_001",
        "https://staging.example.com/login?s3cr3t-value",
        "fill",
        locator,
    )
    logger.update_telemetry(TokenTelemetry(input_tokens=12, output_tokens=4, llm_calls=2))
    log = logger.save("COMPLETE")

    assert log.status == "COMPLETE"
    assert log.token_telemetry.input_tokens == 12
    saved = (tmp_path / "action_log.json").read_text(encoding="utf-8")
    assert "s3cr3t-value" not in saved
    assert "REDACTED" in saved


class MockOrchestratorBrowser:
    def __init__(self):
        self.closed = False
        self.current_url = "https://staging.example.com/login"
        self.mutation_version = 0
        self.click_count = 0
        self.snapshot_manager = None
        self.extract_count = 0
        self.trigger_mutation_on_extract = False
        self.scripts = []
        self.revalidation_state = {
            "count": 1,
            "visible": True,
            "enabled": True,
            "obstructed": False,
            "unobstructed": True,
            "tag": "button",
            "role": "button",
            "accessible_name": "Sign In",
            "context_container": "form#login",
        }

    async def start_session(self, execution_id, headed=False):
        return "started"

    async def close_session(self):
        self.closed = True

    async def navigate(self, url):
        self.current_url = url
        return "navigated"

    async def get_current_url(self):
        return self.current_url

    async def execute_script(self, script, args=None):
        self.scripts.append(script)
        if "MUTATION_VERSION" in script:
            return self.mutation_version
        if "snapshotLength" in script:
            return 1
        if "?.value" in script:
            return "pending"
        if "document.evaluate" in script:
            return dict(self.revalidation_state)
        return True

    async def extract_dom_snapshot(self):
        self.extract_count += 1
        snapshot = {
            "snapshot_id": "page_001",
            "mutation_version": self.mutation_version,
            "elements": [{
                "_locator": LocatorMetadata(
                    type="xpath",
                    value="//*[@id='sign-in']",
                    stability_score="HIGH",
                    rule_tier=3,
                ),
                "tag": "button",
                "role": "button",
                "accessible_name": "Sign In",
                "visible_label": "Sign In",
                "context_container": "form#login",
            }],
        }
        snapshot_id = self.snapshot_manager.create_snapshot(
            snapshot["elements"],
            mutation_version=self.mutation_version,
            current_url=self.current_url,
        )
        if self.trigger_mutation_on_extract and self.extract_count == 1:
            self.mutation_version = 1
        return (
            snapshot_id,
            snapshot,
            {"prompt": self.snapshot_manager.format_llm_payload(
                snapshot_id,
                goal="Sign in",
                current_url=self.current_url,
            )},
        )

    async def click(self, by, value, timeout_ms=None):
        self.click_count += 1
        self.current_url = "https://staging.example.com/orders"
        return "Element clicked"

    async def fill(self, by, value, text, timeout_ms=None):
        return "Text entered"

    async def get_element_text(self, by, value, timeout_ms=None):
        return "Sign In"

    async def get_element_attribute(self, by, value, attribute, timeout_ms=None):
        return "button"


class MockLLMClient:
    def __init__(self):
        self.prompts = []

    async def propose(self, prompt):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            response = LLMResponse.model_validate({
                "snapshot_id": prompt.splitlines()[0].split(": ", 1)[1],
                "proposed_status": "CONTINUE",
                "actions": [{"cmd": "click", "id": 0}],
            })
        else:
            response = LLMResponse.model_validate({
                "snapshot_id": prompt.splitlines()[0].split(": ", 1)[1],
                "proposed_status": "PROPOSE_DONE",
            })
        return LLMResult(response, input_tokens=10, output_tokens=3)


def make_test_orchestrator(browser, snapshot_manager, action_logger, llm_client):
    return Orchestrator(
        browser=browser,
        snapshot_manager=snapshot_manager,
        locator_engine=LocatorEngine(),
        policy_engine=PolicyEngine(),
        verifier=Verifier(browser),
        retry_manager=RetryManager(),
        completion_gate=CompletionGate(),
        action_logger=action_logger,
        llm_client=llm_client,
        max_turns=2,
    )


@pytest.mark.asyncio
async def test_pre_action_script_scrolls_and_reports_obstruction_reason(tmp_path):
    browser = MockOrchestratorBrowser()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    snapshot_id, _, _ = await browser.extract_dom_snapshot()
    logger = ActionLogger(
        "exec_scroll",
        "scroll",
        tmp_path / "action_log.json",
    )
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        logger,
        MockLLMClient(),
    )

    await orchestrator._pre_action_revalidate(snapshot_id, 0)

    script = next(script for script in browser.scripts if "scrollIntoView" in script)
    assert "behavior:'instant'" in script
    assert "window.innerWidth" in script
    assert "document.elementFromPoint(x,y)" in script
    assert "obstruction_reason" in script


@pytest.mark.asyncio
async def test_page_settle_wait_polls_and_supports_existing_browser_stubs(tmp_path):
    class DelayedReadyBrowser(MockOrchestratorBrowser):
        def __init__(self):
            super().__init__()
            self.ready_states = ["interactive", "complete"]

        async def execute_script(self, script, args=None):
            if script == "return document.readyState;":
                return self.ready_states.pop(0)
            return await super().execute_script(script, args)

    browser = DelayedReadyBrowser()
    orchestrator = make_test_orchestrator(
        browser,
        SnapshotManager(),
        ActionLogger("exec_settle", "settle", tmp_path / "settle.json"),
        MockLLMClient(),
    )

    await orchestrator._wait_for_page_settle()

    assert browser.ready_states == []

    class UnimplementedReadyStateBrowser(MockOrchestratorBrowser):
        async def execute_script(self, script, args=None):
            if script == "return document.readyState;":
                raise NotImplementedError
            return await super().execute_script(script, args)

    unimplemented = UnimplementedReadyStateBrowser()
    stub_orchestrator = make_test_orchestrator(
        unimplemented,
        SnapshotManager(),
        ActionLogger("exec_settle_stub", "settle stub", tmp_path / "stub.json"),
        MockLLMClient(),
    )

    await stub_orchestrator._wait_for_page_settle()


@pytest.mark.asyncio
async def test_pre_action_overlay_still_raises_obstructed_error(tmp_path):
    browser = MockOrchestratorBrowser()
    browser.revalidation_state.update({
        "obstructed": True,
        "unobstructed": False,
        "obstruction_reason": "Obstructed by div#modal-backdrop.overlay",
    })
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    snapshot_id, _, _ = await browser.extract_dom_snapshot()
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        ActionLogger("exec_overlay", "overlay", tmp_path / "action_log.json"),
        MockLLMClient(),
    )

    with pytest.raises(
        ObstructedElementError,
        match=r"Obstructed by div#modal-backdrop\.overlay",
    ):
        await orchestrator._pre_action_revalidate(snapshot_id, 0)


@pytest.mark.asyncio
async def test_pre_action_obstruction_is_logged_and_escalated(tmp_path):
    browser = MockOrchestratorBrowser()
    browser.revalidation_state.update({
        "obstructed": True,
        "unobstructed": False,
        "obstruction_reason": "Obstructed by div#modal-backdrop.overlay",
    })
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    logger = ActionLogger(
        "exec_obstructed",
        "obstructed",
        tmp_path / "action_log.json",
    )
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        logger,
        MockLLMClient(),
    )
    workflow = WorkflowInput(
        test_name="obstructed",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
    )

    result = await orchestrator.run(workflow)

    saved = json.loads((tmp_path / "action_log.json").read_text(encoding="utf-8"))
    assert result.status == "NEED_HUMAN"
    assert saved["status"] == "NEED_HUMAN"
    assert saved["steps"][0]["execution_status"] == "skipped"
    assert saved["steps"][0]["error_category"] == "ObstructedElementError"
    assert saved["steps"][0]["error_reason"] == (
        "Obstructed by div#modal-backdrop.overlay"
    )
    assert browser.click_count == 0
    assert browser.closed


@pytest.mark.asyncio
async def test_orchestrator_masks_xpaths_and_prunes_history(tmp_path):
    browser = MockOrchestratorBrowser()
    llm = MockLLMClient()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    locator_engine = LocatorEngine()
    policy = PolicyEngine()
    verifier = Verifier(browser)
    retry = RetryManager()
    gate = CompletionGate()
    logger = ActionLogger(
        "exec_test",
        "login",
        tmp_path / "action_log.json",
    )
    orchestrator = Orchestrator(
        browser=browser,
        snapshot_manager=snapshot_manager,
        locator_engine=locator_engine,
        policy_engine=policy,
        verifier=verifier,
        retry_manager=retry,
        completion_gate=gate,
        action_logger=logger,
        llm_client=llm,
        max_turns=2,
    )
    workflow = WorkflowInput(
        test_name="login",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
        value_refs=["QA_PORTAL_USERNAME", "QA_PORTAL_PASSWORD"],
    )

    log = await orchestrator.run(workflow)

    assert browser.closed
    assert log.status == "CONTINUE" or log.status == "FAIL" or log.status == "COMPLETE"
    assert log.steps[0].page_url == workflow.start_url
    assert len(llm.prompts) == 2
    assert "//@" not in "\n".join(llm.prompts)
    assert "normalize-space(" not in "\n".join(llm.prompts)
    assert "0|button|Sign In" in llm.prompts[0]
    assert "0|button|Sign In" in llm.prompts[1]
    assert (
        "AUTHORIZED_VALUE_REFS: QA_PORTAL_USERNAME, QA_PORTAL_PASSWORD"
        in llm.prompts[0]
    )
    assert "Never return the referenced secret value." in llm.prompts[0]
    saved = json.loads((tmp_path / "action_log.json").read_text(encoding="utf-8"))
    assert saved["token_telemetry"]["llm_calls"] == 2
    assert saved["token_telemetry"]["input_tokens"] == 20
    assert saved["token_telemetry"]["output_tokens"] == 6


@pytest.mark.asyncio
async def test_orchestrator_refreshes_snapshot_after_mutation(tmp_path):
    browser = MockOrchestratorBrowser()
    browser.trigger_mutation_on_extract = True
    llm = MockLLMClient()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    logger = ActionLogger(
        "exec_mutation",
        "mutation",
        tmp_path / "action_log.json",
    )
    orchestrator = Orchestrator(
        browser=browser,
        snapshot_manager=snapshot_manager,
        locator_engine=LocatorEngine(),
        policy_engine=PolicyEngine(),
        verifier=Verifier(browser),
        retry_manager=RetryManager(),
        completion_gate=CompletionGate(),
        action_logger=logger,
        llm_client=llm,
        max_turns=2,
    )
    workflow = WorkflowInput(
        test_name="mutation",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
    )

    await orchestrator.run(workflow)

    assert browser.extract_count >= 2
    assert snapshot_manager._counter >= 2


def _planned_button(locator, label, item_context):
    return {
        "_locator": LocatorMetadata(
            type="xpath",
            value=locator,
            stability_score="HIGH",
            rule_tier=1,
        ),
        "tag": "button",
        "role": "button",
        "accessible_name": label,
        "visible_label": label,
        "context_container": "main",
        "item_context": item_context,
    }


class ShiftingSnapshotBrowser(MockOrchestratorBrowser):
    def __init__(self, snapshots, text_by_locator=None):
        super().__init__()
        self.snapshots = snapshots
        self.text_by_locator = text_by_locator or {}
        self.clicked_locators = []
        self.asserted_locators = []
        self.revalidation_state.update({
            "accessible_name": "Add to cart",
            "context_container": "main",
        })

    async def extract_dom_snapshot(self):
        elements = self.snapshots[min(self.extract_count, len(self.snapshots) - 1)]
        snapshot_id = self.snapshot_manager.create_snapshot(
            elements,
            mutation_version=self.mutation_version,
            current_url=self.current_url,
        )
        self.extract_count += 1
        if self.extract_count == 1:
            self.mutation_version = 1
        return (
            snapshot_id,
            {"snapshot_id": snapshot_id, "elements": elements},
            {"prompt": self.snapshot_manager.format_llm_payload(
                snapshot_id,
                goal="Add the backpack",
                current_url=self.current_url,
            )},
        )

    async def click(self, by, value, timeout_ms=None):
        self.clicked_locators.append(value)
        self.click_count += 1
        return "Element clicked"

    async def get_element_text(self, by, value, timeout_ms=None):
        self.asserted_locators.append(value)
        return self.text_by_locator.get(value, "unrelated item")


class SnapshotPlanLLMClient:
    def __init__(self, responses):
        self.responses = responses
        self.prompts = []

    async def propose(self, prompt):
        self.prompts.append(prompt)
        snapshot_id = prompt.splitlines()[0].split(": ", 1)[1]
        response_data = dict(self.responses[min(len(self.prompts) - 1, len(self.responses) - 1)])
        response_data["snapshot_id"] = snapshot_id
        return LLMResult(
            LLMResponse.model_validate(response_data),
            input_tokens=2,
            output_tokens=1,
        )


@pytest.mark.asyncio
async def test_mid_turn_snapshot_refresh_resolves_shifted_action_and_assertion(tmp_path):
    unrelated = _planned_button(
        "//*[@data-testid='unrelated']",
        "Open details",
        "Other product",
    )
    target = _planned_button(
        "//*[@data-testid='backpack-add']",
        "Add to cart",
        "Sauce Labs Backpack",
    )
    shifted_target = _planned_button(
        "//*[@data-testid='backpack-add']",
        "Add to cart",
        "Sauce Labs Backpack",
    )
    refreshed_elements = [
        _planned_button("//*[@data-testid='other-0']", "Open details", "Other 0"),
        _planned_button("//*[@data-testid='other-1']", "Add to cart", "Sauce Labs Bike Light"),
        _planned_button("//*[@data-testid='other-2']", "Open details", "Other 2"),
        _planned_button("//*[@data-testid='other-3']", "Open details", "Other 3"),
        shifted_target,
    ]
    browser = ShiftingSnapshotBrowser(
        [[unrelated, target], refreshed_elements],
        text_by_locator={"//*[@data-testid='backpack-add']": "Sauce Labs Backpack"},
    )
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    llm = SnapshotPlanLLMClient([{
        "proposed_status": "PROPOSE_DONE",
        "actions": [{"cmd": "click", "id": 1}],
        "assertions": [{
            "cmd": "assert_text",
            "id": 1,
            "operator": "equals",
            "expected": "Sauce Labs Backpack",
        }],
    }])
    logger = ActionLogger(
        "exec_shifted_target",
        "shifted target",
        tmp_path / "action_log.json",
    )
    orchestrator = Orchestrator(
        browser=browser,
        snapshot_manager=snapshot_manager,
        locator_engine=LocatorEngine(),
        policy_engine=PolicyEngine(),
        verifier=Verifier(browser, timeout_seconds=0.02, poll_seconds=0),
        retry_manager=RetryManager(),
        completion_gate=CompletionGate(),
        action_logger=logger,
        llm_client=llm,
        max_turns=2,
    )
    workflow = WorkflowInput(
        test_name="shifted target",
        start_url="https://staging.example.com/products",
        steps=["Add the backpack"],
        expected_assertions=["Backpack is shown"],
    )

    result = await orchestrator.run(workflow)

    assert result.status == "COMPLETE"
    assert browser.clicked_locators == ["//*[@data-testid='backpack-add']"]
    assert browser.asserted_locators == ["//*[@data-testid='backpack-add']"]
    assert result.steps[0].locator.value == "//*[@data-testid='backpack-add']"
    assert result.assertions[0].locator.value == "//*[@data-testid='backpack-add']"
    assert snapshot_manager.get_element_metadata("page_002", 4)["item_context"] == (
        "Sauce Labs Backpack"
    )


@pytest.mark.asyncio
async def test_missing_target_after_refresh_replans_without_clicking_old_index(tmp_path):
    initial_elements = [
        _planned_button("//*[@data-testid='other']", "Open details", "Other product"),
        _planned_button(
            "//*[@data-testid='backpack-add']",
            "Add to cart",
            "Sauce Labs Backpack",
        ),
    ]
    refreshed_elements = [
        _planned_button("//*[@data-testid='other-0']", "Open details", "Other 0"),
        _planned_button(
            "//*[@data-testid='bike-light-add']",
            "Add to cart",
            "Sauce Labs Bike Light",
        ),
    ]
    browser = ShiftingSnapshotBrowser([initial_elements, refreshed_elements])
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    llm = SnapshotPlanLLMClient([
        {
            "proposed_status": "CONTINUE",
            "actions": [{"cmd": "click", "id": 1}],
        },
        {"proposed_status": "PROPOSE_DONE"},
    ])
    logger = ActionLogger(
        "exec_missing_target",
        "missing target",
        tmp_path / "action_log.json",
    )
    orchestrator = Orchestrator(
        browser=browser,
        snapshot_manager=snapshot_manager,
        locator_engine=LocatorEngine(),
        policy_engine=PolicyEngine(),
        verifier=Verifier(browser, timeout_seconds=0.02, poll_seconds=0),
        retry_manager=RetryManager(),
        completion_gate=CompletionGate(),
        action_logger=logger,
        llm_client=llm,
        max_turns=2,
    )
    workflow = WorkflowInput(
        test_name="missing target",
        start_url="https://staging.example.com/products",
        steps=["Add the backpack"],
    )

    await orchestrator.run(workflow)

    assert browser.clicked_locators == []
    assert len(llm.prompts) == 2
    assert "page_002" in llm.prompts[1]
    assert "re-plan against the refreshed snapshot" in llm.prompts[1]


@pytest.mark.asyncio
async def test_assert_visible_with_none_operator_and_expected_uses_defaults(tmp_path):
    class VisibleAssertionBrowser(MockOrchestratorBrowser):
        async def execute_script(self, script, args=None):
            if "getBoundingClientRect().width > 0" in script:
                return True
            return await super().execute_script(script, args)

    class VisibleAssertionLLM:
        async def propose(self, prompt):
            snapshot_id = prompt.splitlines()[0].split(": ", 1)[1]
            response = LLMResponse.model_validate({
                "snapshot_id": snapshot_id,
                "proposed_status": "PROPOSE_DONE",
                "actions": [{"cmd": "click", "id": 0}],
                "assertions": [{
                    "cmd": "assert_visible",
                    "id": 0,
                    "operator": None,
                }],
            })
            return LLMResult(response, input_tokens=1, output_tokens=1)

    browser = VisibleAssertionBrowser()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    logger = ActionLogger(
        "exec_visible_default",
        "visible default",
        tmp_path / "action_log.json",
    )
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        logger,
        VisibleAssertionLLM(),
    )
    assert orchestrator._assertion_operator_and_expected({
        "cmd": "assert_visible",
        "operator": None,
        "expected": None,
    }) == ("equals", True)
    workflow = WorkflowInput(
        test_name="visible default",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
        expected_assertions=["Sign in is visible"],
    )

    result = await orchestrator.run(workflow)

    assert result.status == "COMPLETE"
    assert result.assertions[0].operator == "equals"
    assert result.assertions[0].passed is True
    assert browser.click_count == 1


@pytest.mark.asyncio
async def test_navigation_action_and_destination_assertion_keep_page_ownership(tmp_path):
    browser = MockOrchestratorBrowser()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    llm = SnapshotPlanLLMClient([{
        "proposed_status": "PROPOSE_DONE",
        "actions": [{"cmd": "click", "id": 0}],
        "assertions": [{
            "cmd": "assert_url",
            "operator": "equals",
            "expected": "https://staging.example.com/orders",
        }],
    }])
    logger = ActionLogger(
        "exec_navigation_page_ownership",
        "navigation page ownership",
        tmp_path / "action_log.json",
    )
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        logger,
        llm,
    )
    workflow = WorkflowInput(
        test_name="navigation page ownership",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
        expected_assertions=["Orders page opens"],
    )

    result = await orchestrator.run(workflow)

    assert result.status == "COMPLETE"
    assert result.steps[0].page_url == "https://staging.example.com/login"
    assert result.assertions[0].page_url == "https://staging.example.com/orders"
    assert sum(
        "return document.readyState;" in script for script in browser.scripts
    ) >= 2


@pytest.mark.asyncio
async def test_unhandled_run_error_persists_fail_status_and_propagates(tmp_path):
    class FailingLLM:
        async def propose(self, prompt):
            raise RuntimeError("LLM transport failed")

    browser = MockOrchestratorBrowser()
    snapshot_manager = SnapshotManager()
    browser.snapshot_manager = snapshot_manager
    log_path = tmp_path / "action_log.json"
    orchestrator = make_test_orchestrator(
        browser,
        snapshot_manager,
        ActionLogger("exec_run_error", "run error", log_path),
        FailingLLM(),
    )
    workflow = WorkflowInput(
        test_name="run error",
        start_url="https://staging.example.com/login",
        steps=["Sign in"],
    )

    with pytest.raises(RuntimeError, match="LLM transport failed"):
        await orchestrator.run(workflow)

    saved = json.loads(log_path.read_text(encoding="utf-8"))
    assert saved["status"] == "FAIL"
    assert browser.closed is True
