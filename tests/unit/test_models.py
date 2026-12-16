import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.settings import (
    ALLOWED_DOMAINS,
    MCP_SERVER_COMMAND,
    TIMEOUT_DEFAULTS,
    load_settings,
)
from src.models.action_log import (
    ApprovalRecord,
    AssertionRecord,
    LocatorMetadata,
    ModelTransitionRecord,
    TokenTelemetry,
    VerifiedActionStep,
    VisualRedactionRecord,
    WorkflowExecutionLog,
)
from src.models.ir import ContextHop, IRAssertion, IRLocator, IRStep, TestWorkflowIR
from src.models.llm_contract import LLMResponse
from src.models.workflow import AllowedMutation, WorkflowInput
from src.orchestration.vision_client import VisualFallbackHint


def test_valid_workflow_input_contract():
    workflow = WorkflowInput(
        test_name="verify_login",
        start_url="https://staging.example.com/login",
        steps=["Sign in", "Verify dashboard"],
        value_refs=["QA_EMAIL", "QA_PASSWORD"],
        expected_assertions=["URL contains /dashboard"],
    )

    assert workflow.test_name == "verify_login"
    assert workflow.value_refs == ["QA_EMAIL", "QA_PASSWORD"]


def test_valid_llm_response_contract():
    response = LLMResponse.model_validate(
        {
            "snapshot_id": "page_001",
            "proposed_status": "CONTINUE",
            "actions": [
                {"cmd": "fill", "id": 0, "value_ref": "QA_EMAIL"},
                {"cmd": "fill", "id": 1, "value_ref": "QA_PASSWORD"},
                {"cmd": "click", "id": 2},
            ],
            "assertions": [
                {"cmd": "assert_url", "operator": "contains", "expected": "/dashboard"}
            ],
        }
    )

    assert response.snapshot_id == "page_001"
    assert len(response.actions) == 3
    assert len(response.assertions) == 1


def test_llm_value_ref_schema_documents_environment_name_constraint():
    schema = LLMResponse.model_json_schema()
    pattern = r"^[A-Z][A-Z0-9_]*$"

    assert schema["$defs"]["FillAction"]["properties"]["value_ref"]["pattern"] == pattern
    assert schema["$defs"]["SelectAction"]["properties"]["value_ref"]["anyOf"][0]["pattern"] == pattern
    with pytest.raises(ValidationError):
        LLMResponse.model_validate({
            "snapshot_id": "page_001",
            "proposed_status": "CONTINUE",
            "actions": [{"cmd": "fill", "id": 0, "value_ref": "qa_user"}],
        })


@pytest.mark.parametrize("status", ["DONE", "COMPLETE", "complete", "done"])
def test_llm_response_rejects_unauthorized_status(status):
    with pytest.raises(ValidationError):
        LLMResponse.model_validate(
            {"snapshot_id": "page_001", "proposed_status": status}
        )


def test_llm_response_rejects_missing_snapshot_id():
    with pytest.raises(ValidationError, match="snapshot_id"):
        LLMResponse.model_validate({"proposed_status": "CONTINUE"})


def test_llm_response_rejects_unknown_command():
    with pytest.raises(ValidationError):
        LLMResponse.model_validate(
            {
                "snapshot_id": "page_001",
                "proposed_status": "CONTINUE",
                "actions": [{"cmd": "navigate", "url": "/orders"}],
            }
        )


@pytest.mark.parametrize("extra_field", ["idempotent", "thought"])
def test_llm_response_rejects_extra_authority_fields(extra_field):
    payload = {
        "snapshot_id": "page_001",
        "proposed_status": "CONTINUE",
        "actions": [{"cmd": "click", "id": 2}],
        extra_field: True if extra_field == "idempotent" else "Reasoning",
    }

    with pytest.raises(ValidationError):
        LLMResponse.model_validate(payload)


def test_llm_action_rejects_extra_fields():
    with pytest.raises(ValidationError):
        LLMResponse.model_validate(
            {
                "snapshot_id": "page_001",
                "proposed_status": "CONTINUE",
                "actions": [{"cmd": "click", "id": 2, "idempotent": True}],
            }
        )


@pytest.mark.parametrize(
    "payload",
    [
        {
            "snapshot_id": "page_001",
            "proposed_status": "CONTINUE",
            "actions": [{"cmd": "fill", "id": 0, "value_ref": "{{password}}"}],
        },
        {
            "snapshot_id": "page_001",
            "proposed_status": "CONTINUE",
            "actions": [{"cmd": "select", "id": 0, "value": "{{status}}"}],
        },
    ],
)
def test_llm_response_rejects_raw_secret_templates(payload):
    with pytest.raises(ValidationError):
        LLMResponse.model_validate(payload)


def test_workflow_input_rejects_raw_secret_templates():
    with pytest.raises(ValidationError):
        WorkflowInput(
            test_name="login",
            start_url="https://staging.example.com/login",
            steps=["Enter {{password}}"],
        )


def test_workflow_input_rejects_allowed_domains_field():
    with pytest.raises(ValidationError):
        WorkflowInput.model_validate(
            {
                "test_name": "login",
                "start_url": "https://staging.example.com/login",
                "steps": ["Sign in"],
                "allowed_domains": ["staging.example.com"],
            }
        )


def test_workflow_input_rejects_invalid_value_ref_name():
    with pytest.raises(ValidationError):
        WorkflowInput(
            test_name="login",
            start_url="https://staging.example.com/login",
            steps=["Sign in"],
            value_refs=["lowercase-secret"],
        )


def test_trusted_config_is_valid_and_pinned():
    settings = load_settings()

    assert settings.allowed_domains == ALLOWED_DOMAINS
    assert settings.mcp_server_command == MCP_SERVER_COMMAND
    assert MCP_SERVER_COMMAND == [
        "npx",
        "-y",
        "@angiejones/mcp-selenium@0.2.3",
    ]
    assert settings.timeout_defaults == TIMEOUT_DEFAULTS
    assert settings.is_url_allowed("https://staging.example.com/login")
    assert not settings.is_url_allowed("https://evil.example/login")


def test_locator_rules_have_eight_tiers():
    config_path = Path("config/locator_rules.json")
    rules = json.loads(config_path.read_text(encoding="utf-8"))

    assert len(rules["priority"]) == 8
    assert rules["priority"][0] == "data-testid"
    assert rules["priority"][7] == "normalized_text"


def test_action_log_and_ir_contracts_validate():
    locator = LocatorMetadata(
        type="xpath",
        value="//button[@data-testid='submit']",
        stability_score="HIGH",
        rule_tier=1,
    )
    step = VerifiedActionStep(
        step_id=1,
        snapshot_id="page_001",
        page_url="https://staging.example.com/orders",
        action="click",
        locator=locator,
        execution_status="success",
        verification_status="passed",
        retry_count=0,
        timestamp=datetime.now(timezone.utc),
    )
    assertion = AssertionRecord(
        step_id=1,
        cmd="assert_count",
        operator="gte",
        expected=1,
        actual=3,
        passed=True,
    )
    log = WorkflowExecutionLog(
        execution_id="exec_001",
        test_name="verify_orders",
        status="COMPLETE",
        steps=[step],
        assertions=[assertion],
        token_telemetry=TokenTelemetry(input_tokens=10, output_tokens=5, llm_calls=1),
    )

    ir = TestWorkflowIR(
        test_name="verify_orders",
        start_url="https://staging.example.com/orders",
        pages=["OrdersPage"],
        components=["OrdersFilterBar"],
        steps=[
            IRStep(
                step_id=1,
                page="OrdersPage",
                component="OrdersFilterBar",
                action="click",
                locator_ref="submit_filter",
            )
        ],
        assertions=[
            IRAssertion(
                step_id=1,
                page="OrdersPage",
                component="OrdersFilterBar",
                cmd="assert_count",
                locator_ref="pending_order_rows",
                operator="gte",
                expected=1,
            )
        ],
        environment_secret_refs=["QA_PASSWORD"],
    )

    assert log.status == "COMPLETE"
    assert ir.steps[0].locator_ref == "submit_filter"


@pytest.mark.parametrize(
    "actions",
    [
        [{"cmd": "click", "id": 0}, {"cmd": "click", "id": 1}],
        [{"cmd": "select", "id": 0, "value": "A"}, {"cmd": "select", "id": 1, "value": "B"}],
        [{"cmd": "click", "id": 0}, {"cmd": "select", "id": 1, "value": "B"}],
    ],
)
def test_llm_response_rejects_multiple_state_changing_actions_per_turn(actions):
    with pytest.raises(ValidationError, match="At most one click or select"):
        LLMResponse.model_validate({
            "snapshot_id": "page_001",
            "proposed_status": "CONTINUE",
            "actions": actions,
        })


def test_action_log_accepts_model_transitions_and_reconciliation_outcome():
    locator = LocatorMetadata(
        type="xpath",
        value="//*[@id='submit']",
        stability_score="HIGH",
        rule_tier=3,
    )
    step = VerifiedActionStep(
        step_id=1,
        snapshot_id="page_001",
        page_url="https://staging.example.com/orders",
        action="click",
        locator=locator,
        execution_status="success",
        verification_status="passed",
        retry_count=0,
        timestamp=datetime.now(timezone.utc),
        reconciliation_outcome="CONFIRMED_COMPLETED",
    )
    transition = ModelTransitionRecord(
        turn=2,
        from_model="primary-model",
        to_model="fallback-model",
        reason="HTTP 429 rate-limit retries exhausted",
        http_status=429,
        retry_count=3,
        timestamp=datetime.now(timezone.utc),
    )
    log = WorkflowExecutionLog(
        execution_id="exec_002",
        test_name="verify_orders",
        status="COMPLETE",
        steps=[step],
        model_transitions=[transition],
    )

    assert log.steps[0].reconciliation_outcome == "CONFIRMED_COMPLETED"
    assert log.model_transitions[0].to_model == "fallback-model"


def test_allowed_mutation_schema_and_frozen_approval_record():
    workflow = WorkflowInput(
        test_name="create_order",
        start_url="https://staging.example.com/orders",
        steps=["Create order"],
        allowed_mutations=[
            AllowedMutation(
                operation="create",
                resource_type="order",
                permitted_scope="/orders",
                approval_required=False,
            )
        ],
    )
    assert workflow.allowed_mutations[0].operation == "create"

    with pytest.raises(ValidationError, match="raw secret templates"):
        AllowedMutation(
            operation="update",
            resource_type="profile",
            permitted_scope="{{SECRET}}",
        )

    approval = ApprovalRecord(
        run_id="run_1",
        action_hash="abc123",
        approver_id="qa.engineer@example.com",
        timestamp=datetime.now(timezone.utc),
        decision="approved",
        operation="delete",
        risk_tier="destructive_irreversible",
        target_label="Delete account",
    )
    with pytest.raises(ValidationError):
        approval.decision = "rejected"  # type: ignore[misc]


def test_context_hop_enforces_css_only_shadow_and_backward_compatibility():
    # Backward compatibility: legacy IRLocator & VerifiedActionStep default context_chain=[]
    flat_locator = IRLocator(
        locator_ref="btn",
        page="HomePage",
        type="xpath",
        value="//*[@id='btn']",
    )
    assert flat_locator.context_chain == []

    # Reject XPath on shadow ContextHop
    with pytest.raises(ValidationError, match="strategy='css'"):
        ContextHop(type="shadow", locator="//custom-card", strategy="xpath")

    # Reject XPath target locator when shadow hop is present
    shadow_hop = ContextHop(type="shadow", locator="custom-card", strategy="css")
    with pytest.raises(ValidationError, match="type='css'"):
        IRLocator(
            locator_ref="inner_btn",
            page="HomePage",
            type="xpath",
            value="//button",
            context_chain=[shadow_hop],
        )

    # Reject XPath iframe hop nested after a shadow hop
    with pytest.raises(ValidationError, match="strategy='css'"):
        IRLocator(
            locator_ref="nested_btn",
            page="HomePage",
            type="css",
            value="button.save",
            context_chain=[
                shadow_hop,
                ContextHop(type="iframe", locator="//iframe", strategy="xpath"),
            ],
        )

    # Valid nested iframe -> shadow -> css target
    valid = IRLocator(
        locator_ref="shadow_save",
        page="HomePage",
        type="css",
        value="button.save",
        context_chain=[
            ContextHop(type="iframe", locator="iframe#checkout", strategy="css"),
            shadow_hop,
        ],
    )
    assert len(valid.context_chain) == 2


def test_legacy_json_without_context_chain_deserializes_cleanly():
    legacy_log_json = json.dumps({
        "execution_id": "exec_legacy_001",
        "test_name": "legacy_checkout",
        "status": "COMPLETE",
        "start_url": "https://staging.example.com/cart",
        "steps": [
            {
                "step_id": 1,
                "snapshot_id": "page_001",
                "page_url": "https://staging.example.com/cart",
                "action": "click",
                "locator": {
                    "type": "xpath",
                    "value": "//*[@id='checkout']",
                    "stability_score": "HIGH",
                    "rule_tier": 3,
                },
                "execution_status": "success",
                "verification_status": "passed",
                "timestamp": "2026-01-01T00:00:00Z",
            }
        ],
        "assertions": [
            {
                "step_id": 1,
                "cmd": "assert_text",
                "operator": "equals",
                "expected": "Order Summary",
                "actual": "Order Summary",
                "passed": True,
                "locator": {
                    "type": "xpath",
                    "value": "//h1",
                    "stability_score": "MEDIUM",
                    "rule_tier": 6,
                },
                "page_url": "https://staging.example.com/checkout",
            }
        ],
    })
    parsed_log = WorkflowExecutionLog.model_validate_json(legacy_log_json)
    assert parsed_log.steps[0].context_chain == []
    assert parsed_log.assertions[0].context_chain == []

    legacy_ir_json = json.dumps({
        "test_name": "legacy_checkout",
        "start_url": "https://staging.example.com/cart",
        "pages": ["CartPage"],
        "components": [],
        "steps": [
            {
                "step_id": 1,
                "action": "click",
                "page": "CartPage",
                "locator_ref": "checkout_btn",
            }
        ],
        "assertions": [
            {
                "step_id": 1,
                "cmd": "assert_text",
                "operator": "equals",
                "expected": "Order Summary",
                "page": "CartPage",
                "locator_ref": "heading",
            }
        ],
        "locators": [
            {
                "locator_ref": "checkout_btn",
                "page": "CartPage",
                "type": "xpath",
                "value": "//*[@id='checkout']",
            },
            {
                "locator_ref": "heading",
                "page": "CartPage",
                "type": "xpath",
                "value": "//h1",
            },
        ],
    })
    parsed_ir = TestWorkflowIR.model_validate_json(legacy_ir_json)
    assert parsed_ir.steps[0].context_chain == []
    assert parsed_ir.assertions[0].context_chain == []
    assert all(loc.context_chain == [] for loc in parsed_ir.locators)
    assert parsed_log.visual_fallback_invocations == 0
    assert parsed_log.visual_trigger_reasons == []
    assert parsed_log.visual_redaction_outcomes == []


def test_visual_redaction_telemetry_and_read_only_hint_contracts():
    assert set(TokenTelemetry.model_fields.keys()) == {
        "input_tokens",
        "output_tokens",
        "llm_calls",
        "retry_tokens",
    }
    rec = VisualRedactionRecord(
        turn=2,
        trigger_reason="canvas_or_image_control_detected",
        outcome="blocked_fail_closed",
        blocked_reason="Cross-origin iframe visible on screen",
        masked_region_count=0,
        timestamp=datetime.now(timezone.utc),
    )
    with pytest.raises(ValidationError):
        rec.outcome = "redacted_and_sent"  # type: ignore[misc]

    hint = VisualFallbackHint(
        target_description="Signature canvas area below billing summary",
        matched_label="Sign here",
        control_type="canvas",
        confidence="MEDIUM",
    )
    assert hint.control_type == "canvas"

    with pytest.raises(ValidationError, match="forbidden HTML, XPath, or template syntax"):
        VisualFallbackHint(target_description="<html onclick='x'>Click //*[@id='x']")
