from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from config.settings import TrustedSettings
from src.browser.locator_engine import LocatorEngine
from src.browser.mcp_client import SeleniumMCPClient
from src.browser.snapshot_manager import SnapshotManager
from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuilder
from src.compiler.validator import Validator
from src.execution.action_logger import ActionLogger
from src.execution.completion_gate import CompletionGate
from src.execution.policy_engine import PolicyEngine
from src.execution.retry_manager import RetryManager
from src.execution.verifier import Verifier
from src.models.llm_contract import LLMResponse
from src.models.workflow import WorkflowInput
from src.orchestration.llm_client import LLMResult
from src.orchestration.orchestrator import Orchestrator
from tests.fixtures.mock_portal_server import MockPortalServer


class ScriptedLLMClient:
    def __init__(self) -> None:
        self.calls = 0

    async def propose(self, prompt: str) -> LLMResult:
        self.calls += 1
        snapshot_id = next(
            line.split(": ", 1)[1]
            for line in prompt.splitlines()
            if line.startswith("SNAPSHOT_ID:")
        )
        proposals = [
            {
                "proposed_status": "CONTINUE",
                "actions": [
                    {"cmd": "fill", "id": 0, "value_ref": "QA_PORTAL_USERNAME"},
                    {"cmd": "fill", "id": 1, "value_ref": "QA_PORTAL_PASSWORD"},
                ],
            },
            {
                "proposed_status": "CONTINUE",
                "actions": [{"cmd": "click", "id": 2}],
            },
            {
                "proposed_status": "CONTINUE",
                "actions": [{"cmd": "select", "id": 0, "value": "Pending"}],
            },
            {
                "proposed_status": "PROPOSE_DONE",
                "assertions": [
                    {
                        "cmd": "assert_text",
                        "id": 1,
                        "operator": "contains",
                        "expected": "Pending",
                    },
                    {
                        "cmd": "assert_url",
                        "operator": "contains",
                        "expected": "/orders",
                    },
                ],
            },
        ]
        proposal = proposals[self.calls - 1]
        return LLMResult(
            response=LLMResponse.model_validate({
                "snapshot_id": snapshot_id,
                **proposal,
            }),
            input_tokens=25,
            output_tokens=8,
        )


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_real_full_workflow_and_standalone_compilation(tmp_path, monkeypatch):
    username = "qa_user"
    password = "qa_local_secret"
    monkeypatch.setenv("QA_PORTAL_USERNAME", username)
    monkeypatch.setenv("QA_PORTAL_PASSWORD", password)

    settings = TrustedSettings(
        allowed_domains=["127.0.0.1", "localhost"],
        mcp_server_command=["npx", "-y", "@angiejones/mcp-selenium@0.2.3"],
        timeout_defaults={
            "browser_start_seconds": 30,
            "page_load_seconds": 30,
            "locator_seconds": 10,
            "assertion_seconds": 10,
        },
    )
    with MockPortalServer() as server:
        workflow = WorkflowInput(
            test_name="full_pending_orders",
            start_url=server.url,
            steps=[
                "Enter the QA credentials",
                "Sign in to the portal",
                "Filter the orders to Pending",
                "Verify a pending order and the Orders URL",
            ],
            value_refs=["QA_PORTAL_USERNAME", "QA_PORTAL_PASSWORD"],
            expected_assertions=[
                "Pending order button text contains Pending",
                "URL contains /orders",
            ],
        )
        policy = PolicyEngine(settings=settings)
        snapshots = SnapshotManager()
        locators = LocatorEngine()
        browser = SeleniumMCPClient(
            execution_id="e2e-full",
            locator_engine=locators,
            snapshot_manager=snapshots,
        )
        logger = ActionLogger(
            execution_id="e2e-full",
            test_name=workflow.test_name,
            workflow_id="full-workflow-e2e",
            output_path=tmp_path / "action_log.json",
            redactor=policy.redactor,
        )
        llm = ScriptedLLMClient()
        orchestrator = Orchestrator(
            browser=browser,
            snapshot_manager=snapshots,
            locator_engine=locators,
            policy_engine=policy,
            verifier=Verifier(browser, timeout_seconds=5),
            retry_manager=RetryManager(),
            completion_gate=CompletionGate(),
            action_logger=logger,
            llm_client=llm,
            max_turns=5,
        )

        execution_log = await orchestrator.run(workflow)
        assert execution_log.status == "COMPLETE"
        assert execution_log.token_telemetry.llm_calls == 4
        assert execution_log.token_telemetry.input_tokens == 100
        assert execution_log.token_telemetry.output_tokens == 32
        assert execution_log.token_telemetry.retry_tokens == 0
        assert all(assertion.passed for assertion in execution_log.assertions)

        saved_log = json.loads((tmp_path / "action_log.json").read_text(encoding="utf-8"))
        assert saved_log["status"] == "COMPLETE"
        assert saved_log["token_telemetry"]["llm_calls"] == 4
        assert password not in json.dumps(saved_log)

        ir = IRBuilder().build(execution_log, workflow)
        output = tmp_path / "generated"
        Compiler().render(ir, output)
        report = Validator().validate(ir, output)
        assert report.ir_valid and report.syntax_valid and report.imports_valid and report.collected

        generated_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in output.rglob("*.py")
        )
        assert password not in generated_text
        assert "os.getenv('QA_PORTAL_PASSWORD')" in generated_text

        env = os.environ.copy()
        env["PYTHONPATH"] = str(output) + os.pathsep + str(Path.cwd())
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
