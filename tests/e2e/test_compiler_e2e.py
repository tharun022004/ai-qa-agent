from datetime import datetime, timezone
import os
import subprocess
import sys

import pytest

from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuilder
from src.compiler.validator import Validator
from src.models.action_log import (
    AssertionRecord,
    LocatorMetadata,
    TokenTelemetry,
    VerifiedActionStep,
    WorkflowExecutionLog,
)
from src.models.workflow import WorkflowInput
from tests.fixtures.mock_portal_server import MockPortalServer


@pytest.mark.e2e
def test_compiler_generates_and_runs_standalone_suite(tmp_path, monkeypatch):
    username = "qa_user"
    password = "qa_local_secret"
    monkeypatch.setenv("QA_PORTAL_USERNAME", username)
    monkeypatch.setenv("QA_PORTAL_PASSWORD", password)

    with MockPortalServer() as server:
        workflow = WorkflowInput(
            test_name="compiler_pending_orders",
            start_url=server.url,
            steps=["Enter credentials", "Sign in", "Filter pending orders"],
            value_refs=["QA_PORTAL_USERNAME", "QA_PORTAL_PASSWORD"],
            expected_assertions=["A pending order is visible"],
        )
        login_page = server.url
        orders_page = server.url.rstrip("/") + "/orders"
        verified_steps = [
            VerifiedActionStep(
                step_id=1,
                snapshot_id="page_001",
                page_url=login_page,
                action="fill",
                locator=LocatorMetadata(
                    type="xpath",
                    value="//*[@id='username']",
                    stability_score="HIGH",
                    rule_tier=3,
                ),
                execution_status="success",
                verification_status="passed",
                timestamp=datetime.now(timezone.utc),
                value_ref="QA_PORTAL_USERNAME",
            ),
            VerifiedActionStep(
                step_id=2,
                snapshot_id="page_001",
                page_url=login_page,
                action="fill",
                locator=LocatorMetadata(
                    type="xpath",
                    value="//*[@id='password']",
                    stability_score="HIGH",
                    rule_tier=3,
                ),
                execution_status="success",
                verification_status="passed",
                timestamp=datetime.now(timezone.utc),
                value_ref="QA_PORTAL_PASSWORD",
            ),
            VerifiedActionStep(
                step_id=3,
                snapshot_id="page_001",
                page_url=orders_page,
                action="click",
                locator=LocatorMetadata(
                    type="xpath",
                    value="//*[@data-testid='login-submit']",
                    stability_score="HIGH",
                    rule_tier=1,
                ),
                execution_status="success",
                verification_status="passed",
                timestamp=datetime.now(timezone.utc),
            ),
            VerifiedActionStep(
                step_id=4,
                snapshot_id="page_002",
                page_url=orders_page,
                action="select",
                locator=LocatorMetadata(
                    type="xpath",
                    value="//*[@id='status-filter']",
                    stability_score="HIGH",
                    rule_tier=3,
                ),
                execution_status="success",
                verification_status="passed",
                timestamp=datetime.now(timezone.utc),
                value="Pending",
            ),
        ]
        pending_locator = LocatorMetadata(
            type="xpath",
            value="//*[@data-testid='pending-order-1001']",
            stability_score="HIGH",
            rule_tier=1,
        )
        log = WorkflowExecutionLog(
            execution_id="exec_compiler_e2e",
            workflow_id="workflow_compiler_e2e",
            test_name=workflow.test_name,
            status="COMPLETE",
            steps=verified_steps,
            assertions=[
                AssertionRecord(
                    step_id=4,
                    cmd="assert_text",
                    operator="contains",
                    expected="Pending",
                    actual="Pending order #1001",
                    passed=True,
                    locator=pending_locator,
                    page_url=orders_page,
                )
            ],
            token_telemetry=TokenTelemetry(
                input_tokens=0,
                output_tokens=0,
                llm_calls=0,
                retry_tokens=0,
            ),
        )

        ir = IRBuilder().build(log, workflow)
        output = tmp_path / "generated"
        Compiler().render(ir, output)
        report = Validator().validate(ir, output)
        assert report.collected

        generated_sources = [
            path.read_text(encoding="utf-8")
            for path in output.rglob("*.py")
        ]
        generated_text = "\n".join(generated_sources)
        assert username not in generated_text
        assert password not in generated_text
        assert "os.getenv('QA_PORTAL_PASSWORD')" in generated_text

        env = os.environ.copy()
        env["PYTHONPATH"] = str(output) + os.pathsep + str(
            output.parents[1]
        )
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-v", "tests"],
            cwd=output,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
