from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from src.browser.capability_matrix import BrowserCapabilityMatrix
from src.browser.mcp_client import SeleniumMCPClient
from src.browser.pii_redactor import PIIRedactionBlockedError, PIIScreenshotRedactor
from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuilder
from src.compiler.validator import Validator
from src.execution.verifier import Verifier
from src.models.action_log import (
    AssertionRecord,
    LocatorMetadata,
    TokenTelemetry,
    VerifiedActionStep,
    WorkflowExecutionLog,
)
from src.models.ir import ContextHop
from tests.benchmark.evaluator import evaluate_capability_matrix
from tests.benchmark.fixtures_server import StageAFixtureCluster
from tests.benchmark.models import LiveDiscoveryRunResult
from tests.benchmark.zero_token_audit import run_compiled_suite_with_zero_token_audit


def _build_client(execution_id: str) -> SeleniumMCPClient:
    return SeleniumMCPClient(
        execution_id=execution_id,
        allowed_domains=["127.0.0.1", "localhost"],
        headed=False,
    )


@pytest.mark.integration
@pytest.mark.benchmark
@pytest.mark.asyncio
async def test_stage_a_open_shadow_nested_contexts_and_compiled_replay(tmp_path: Path):
    with StageAFixtureCluster() as cluster:
        client = _build_client("stage_a_shadow_nested")
        try:
            await client.start_session("stage_a_shadow_nested", headed=False)
            target_url = f"{cluster.primary_url}/shadow-nested"
            await client.navigate(target_url)

            snapshot_id, payload, _ = await client.extract_dom_snapshot()
            assert snapshot_id == "page_001"
            elements = payload["elements"]

            # Closed Shadow DOM must be flagged as inaccessible and never fabricated into elements
            closed_hosts = payload["closed_shadow_hosts"]
            assert any(h.get("id_attribute") == "closed-host" for h in closed_hosts)
            assert not any("closed secret button" in (e.get("accessible_name") or "").lower() for e in elements)

            shadow_note = next(e for e in elements if e.get("data-testid") == "shadow-note")
            shadow_btn = next(e for e in elements if e.get("data-testid") == "shadow-action")
            nested_save = next(e for e in elements if e.get("data-testid") == "nested-save")
            inner_frame_btn = next(e for e in elements if e.get("data-testid") == "inner-frame-btn")

            assert shadow_note["in_shadow"] is True and shadow_note["locator_type"] == "css"
            assert shadow_btn["in_shadow"] is True and shadow_btn["locator_type"] == "css"
            assert nested_save["in_iframe"] is True and nested_save["in_shadow"] is True
            assert [h["type"] for h in nested_save["context_chain"]] == ["iframe", "shadow"]
            assert [h["type"] for h in inner_frame_btn["context_chain"]] == ["shadow", "iframe"]

            # Execute live in-context fill, click, and assertions
            await client.fill_in_context("css", shadow_note["locator"], "hello-shadow", shadow_note["context_chain"])
            await client.click_in_context("css", shadow_btn["locator"], shadow_btn["context_chain"])
            await client.click_in_context("css", nested_save["locator"], nested_save["context_chain"])
            await client.click_in_context(
                inner_frame_btn["locator_type"],
                inner_frame_btn["locator"],
                inner_frame_btn["context_chain"],
            )

            verifier = Verifier(client, timeout_seconds=5.0)
            nested_status_chain = [ContextHop(**h) for h in nested_save["context_chain"]]
            res_nested = await verifier.verify_assertion({
                "cmd": "assert_text",
                "by": "css",
                "locator": '[data-testid="nested-status"]',
                "operator": "equals",
                "expected": "Nested Saved",
                "context_chain": nested_status_chain,
            })
            assert res_nested.passed is True

            # Compile and run 0-token replay against the same multi-context fixture
            now = datetime.now(timezone.utc)
            log = WorkflowExecutionLog(
                execution_id="stage_a_shadow_compile",
                test_name="stage_a_shadow_nested",
                status="COMPLETE",
                start_url=target_url,
                steps=[
                    VerifiedActionStep(
                        step_id=1,
                        snapshot_id="page_001",
                        page_url=target_url,
                        action="click",
                        locator=LocatorMetadata(type="css", value=shadow_btn["locator"], stability_score="HIGH", rule_tier=1),
                        execution_status="success",
                        verification_status="passed",
                        timestamp=now,
                        context_chain=[ContextHop(**h) for h in shadow_btn["context_chain"]],
                    ),
                    VerifiedActionStep(
                        step_id=2,
                        snapshot_id="page_001",
                        page_url=target_url,
                        action="click",
                        locator=LocatorMetadata(type="css", value=nested_save["locator"], stability_score="HIGH", rule_tier=1),
                        execution_status="success",
                        verification_status="passed",
                        timestamp=now,
                        context_chain=nested_status_chain,
                    ),
                    VerifiedActionStep(
                        step_id=3,
                        snapshot_id="page_001",
                        page_url=target_url,
                        action="click",
                        locator=LocatorMetadata(type=inner_frame_btn["locator_type"], value=inner_frame_btn["locator"], stability_score="HIGH", rule_tier=1),
                        execution_status="success",
                        verification_status="passed",
                        timestamp=now,
                        context_chain=[ContextHop(**h) for h in inner_frame_btn["context_chain"]],
                    ),
                ],
                assertions=[
                    AssertionRecord(
                        step_id=2,
                        cmd="assert_text",
                        operator="equals",
                        expected="Nested Saved",
                        actual="Nested Saved",
                        passed=True,
                        locator=LocatorMetadata(type="css", value='[data-testid="nested-status"]', stability_score="HIGH", rule_tier=1),
                        page_url=target_url,
                        context_chain=nested_status_chain,
                    ),
                    AssertionRecord(
                        step_id=3,
                        cmd="assert_text",
                        operator="equals",
                        expected="Inner Frame Done",
                        actual="Inner Frame Done",
                        passed=True,
                        locator=LocatorMetadata(type="css", value='[data-testid="inner-frame-status"]', stability_score="HIGH", rule_tier=1),
                        page_url=target_url,
                        context_chain=[ContextHop(**h) for h in inner_frame_btn["context_chain"]],
                    ),
                ],
                token_telemetry=TokenTelemetry(),
            )
            ir = IRBuilder().build(log)
            suite_dir = tmp_path / "shadow_suite"
            Compiler().render(ir, suite_dir)
            report = Validator().validate(ir, suite_dir)
            assert report.collected

            proc, audit = run_compiled_suite_with_zero_token_audit(suite_dir)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert audit.verified_zero_token is True
        finally:
            await client.close_session()


@pytest.mark.integration
@pytest.mark.benchmark
@pytest.mark.asyncio
async def test_stage_a_two_port_cross_origin_iframe_and_cleanup(tmp_path: Path):
    with StageAFixtureCluster() as cluster:
        port_a, port_b = cluster.ports
        assert port_a != port_b
        client = _build_client("stage_a_xorigin")
        try:
            await client.start_session("stage_a_xorigin", headed=False)
            target_url = f"{cluster.primary_url}/cross-origin"
            await client.navigate(target_url)

            _, payload, _ = await client.extract_dom_snapshot()
            assert len(payload["cross_origin_iframes"]) >= 1
            assert payload["cross_origin_iframes"][0]["inside_shadow"] is False

            elements = payload["elements"]
            partner_btn = next(e for e in elements if e.get("data-testid") == "partner-confirm")
            parent_btn = next(e for e in elements if e.get("data-testid") == "parent-verify")
            assert partner_btn["in_iframe"] is True

            await client.click_in_context(
                partner_btn["locator_type"],
                partner_btn["locator"],
                partner_btn["context_chain"],
            )
            verifier = Verifier(client, timeout_seconds=5.0)
            partner_chain = [ContextHop(**h) for h in partner_btn["context_chain"]]
            res_partner = await verifier.verify_assertion({
                "cmd": "assert_text",
                "by": "xpath",
                "locator": "//*[@data-testid='partner-status']",
                "operator": "equals",
                "expected": "Partner Confirmed",
                "context_chain": partner_chain,
            })
            assert res_partner.passed is True

            # Verify default_content() cleanup restored top-level parent document access
            await client.click(parent_btn["locator_type"], parent_btn["locator"])
            res_parent = await verifier.verify_assertion({
                "cmd": "assert_text",
                "by": "xpath",
                "locator": "//*[@data-testid='parent-status']",
                "operator": "equals",
                "expected": "Parent Active",
            })
            assert res_parent.passed is True

            # Cross-origin iframe nested inside Shadow DOM must be skipped cleanly at MCP runtime
            await client.navigate(f"{cluster.primary_url}/cross-origin-in-shadow")
            _, shadow_xo_payload, _ = await client.extract_dom_snapshot()
            assert any(f.get("inside_shadow") is True for f in shadow_xo_payload["cross_origin_iframes"])
            assert not any(e.get("data-testid") == "partner-confirm" for e in shadow_xo_payload["elements"])
            assert any(e.get("data-testid") == "outer-safe-btn" for e in shadow_xo_payload["elements"])

            # Compile and execute 0-token replay for the cross-origin + parent flow
            now = datetime.now(timezone.utc)
            log = WorkflowExecutionLog(
                execution_id="stage_a_xorigin_compile",
                test_name="stage_a_cross_origin",
                status="COMPLETE",
                start_url=target_url,
                steps=[
                    VerifiedActionStep(
                        step_id=1,
                        snapshot_id="page_001",
                        page_url=target_url,
                        action="click",
                        locator=LocatorMetadata(type=partner_btn["locator_type"], value=partner_btn["locator"], stability_score="HIGH", rule_tier=1),
                        execution_status="success",
                        verification_status="passed",
                        timestamp=now,
                        context_chain=partner_chain,
                    ),
                    VerifiedActionStep(
                        step_id=2,
                        snapshot_id="page_001",
                        page_url=target_url,
                        action="click",
                        locator=LocatorMetadata(type=parent_btn["locator_type"], value=parent_btn["locator"], stability_score="HIGH", rule_tier=1),
                        execution_status="success",
                        verification_status="passed",
                        timestamp=now,
                    ),
                ],
                assertions=[
                    AssertionRecord(
                        step_id=1,
                        cmd="assert_text",
                        operator="equals",
                        expected="Partner Confirmed",
                        actual="Partner Confirmed",
                        passed=True,
                        locator=LocatorMetadata(type="css", value='[data-testid="partner-status"]', stability_score="HIGH", rule_tier=1),
                        page_url=target_url,
                        context_chain=partner_chain,
                    ),
                    AssertionRecord(
                        step_id=2,
                        cmd="assert_text",
                        operator="equals",
                        expected="Parent Active",
                        actual="Parent Active",
                        passed=True,
                        locator=LocatorMetadata(type="xpath", value="//*[@data-testid='parent-status']", stability_score="HIGH", rule_tier=1),
                        page_url=target_url,
                    ),
                ],
                token_telemetry=TokenTelemetry(),
            )
            ir = IRBuilder().build(log)
            suite_dir = tmp_path / "xorigin_suite"
            Compiler().render(ir, suite_dir)
            Validator().validate(ir, suite_dir)
            proc, audit = run_compiled_suite_with_zero_token_audit(suite_dir)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert audit.verified_zero_token is True
        finally:
            await client.close_session()


@pytest.mark.integration
@pytest.mark.benchmark
@pytest.mark.asyncio
async def test_stage_a_virtualized_tables_and_a11y_widgets():
    with StageAFixtureCluster() as cluster:
        client = _build_client("stage_a_virtual_a11y")
        try:
            await client.start_session("stage_a_virtual_a11y", headed=False)
            await client.navigate(f"{cluster.primary_url}/virtualized")
            _, v_payload, _ = await client.extract_dom_snapshot()
            assert len(v_payload["virtualized_containers"]) >= 2

            stable_rows = await client.discover_virtualized_rows(
                "#stable-virtual-grid",
                max_rendered_rows=20,
                max_scroll_iterations=4,
            )
            assert len(stable_rows) > 6
            assert client.last_virtualized_discovery["identity_mode"] == "stable_id"
            assert client.last_virtualized_discovery["identity_reliable"] is True

            recycled_rows = await client.discover_virtualized_rows(
                "#recycled-virtual-grid",
                max_rendered_rows=20,
                max_scroll_iterations=4,
            )
            assert len(recycled_rows) >= 5
            assert client.last_virtualized_discovery["identity_mode"] == "heuristic_text"
            assert client.last_virtualized_discovery["identity_reliable"] is False
            assert client.last_virtualized_discovery["reliability_warning"]

            # Accessibility widgets and visible vs. hidden SPA modal scoping
            await client.navigate(f"{cluster.primary_url}/a11y-widgets")
            snap_id, a11y_payload, _ = await client.extract_dom_snapshot()
            assert not any(
                e.get("data-testid") == "hidden-modal-btn" and e.get("in_modal")
                for e in a11y_payload["elements"]
            )
            combo = next(e for e in a11y_payload["elements"] if e.get("role") == "combobox")
            assert combo["aria_controls"] == "region-listbox"
            assert combo["aria_activedescendant"] == "opt-us"

            open_modal_btn = next(e for e in a11y_payload["elements"] if e.get("data-testid") == "open-modal-btn")
            await client.click(open_modal_btn["locator_type"], open_modal_btn["locator"])
            modal_snap_id, _, _ = await client.extract_dom_snapshot()
            scoped_prompt = client.snapshot_manager.format_llm_payload(
                modal_snap_id,
                goal="Confirm modal",
                current_url=f"{cluster.primary_url}/a11y-widgets",
                retry_turn=False,
            )
            assert "MODAL_SCOPE: active_dialog_only" in scoped_prompt
            assert "Confirm Update" in scoped_prompt
        finally:
            await client.close_session()


@pytest.mark.integration
@pytest.mark.benchmark
@pytest.mark.asyncio
async def test_stage_a_canvas_and_pii_redaction_honest_reporting():
    with StageAFixtureCluster() as cluster:
        client = _build_client("stage_a_canvas_pii")
        canvas_live_verified = False
        try:
            await client.start_session("stage_a_canvas_pii", headed=False)
            await client.navigate(f"{cluster.primary_url}/canvas-pii")
            _, payload, _ = await client.extract_dom_snapshot()

            assert any(ctrl.get("tag") == "canvas" for ctrl in payload["visual_controls"])
            regions = await client.extract_sensitive_regions()
            assert regions["viewport"]["width"] > 0
            assert regions["viewport"]["height"] > 0
            assert regions["viewport"]["dpr"] > 0
            assert len(regions["regions"]) >= 3
            assert any(c.get("text") for c in regions.get("text_candidates") or [])

            redactor = PIIScreenshotRedactor()
            try:
                png_bytes = await client.capture_in_memory_screenshot_bytes()
            except PIIRedactionBlockedError as exc:
                # Refinement #2: external MCP server failed closed; NEVER promote live_canvas_visual_verified
                assert "screenshot" in str(exc).lower() or "png" in str(exc).lower() or "disk" in str(exc).lower()
                canvas_live_verified = False
            else:
                result = redactor.redact_png(png_bytes, regions)
                assert result.masked_region_count >= 1
                assert result.redacted_png.startswith(b"\x89PNG\r\n\x1a\n")

                # Toggling an opaque overlay over sensitive content must fail closed
                overlay_btn = next(e for e in payload["elements"] if e.get("data-testid") == "toggle-opaque-overlay")
                await client.click(overlay_btn["locator_type"], overlay_btn["locator"])
                overlay_regions = await client.extract_sensitive_regions()
                assert any(r.get("kind") == "opaque_overlay" for r in overlay_regions["uninspectable_regions"])
                with pytest.raises(PIIRedactionBlockedError):
                    redactor.redact_png(png_bytes, overlay_regions)
                canvas_live_verified = True

            matrix = evaluate_capability_matrix([
                LiveDiscoveryRunResult(
                    scenario_id="STAGE_A_06_CANVAS_AND_PII_REDACTION",
                    stage="stage_a",
                    run_index=1,
                    execution_mode="live_browser",
                    passed=True,
                    status="COMPLETE",
                    duration_seconds=1.0,
                    capability_evidence={"canvas_controls": canvas_live_verified},
                )
            ])
            expected_status = "supported" if canvas_live_verified else "partially_supported"
            assert matrix["canvas_controls"].status == expected_status
            assert isinstance(matrix, dict) and isinstance(BrowserCapabilityMatrix.evaluate(), dict)
        finally:
            await client.close_session()
