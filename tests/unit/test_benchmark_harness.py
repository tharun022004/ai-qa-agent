from __future__ import annotations

import json
import socket
import subprocess
import urllib.request
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.models.action_log import TokenTelemetry
from src.orchestration.llm_client import OpenAICompatibleLLMClient
from src.orchestration.vision_client import OpenAICompatibleVisionClient
from tests.benchmark.evaluator import (
    aggregate_report,
    classify_failure,
    evaluate_capability_matrix,
    render_markdown_report,
)
from tests.benchmark.fixtures_server import StageAFixtureCluster
from tests.benchmark.models import (
    LiveDiscoveryRunResult,
    ReplayRunResult,
    ZeroTokenAudit,
)
from tests.benchmark.runner import (
    collect_environment_metadata,
    get_git_metadata,
    write_benchmark_report,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, STAGE_B_SCENARIOS
from tests.benchmark.zero_token_audit import (
    ZeroTokenReplayAuditor,
    is_llm_or_external_url,
    run_compiled_suite_with_zero_token_audit,
)


def test_stage_a_fixture_cluster_serves_two_origins_and_cleans_up():
    with StageAFixtureCluster() as cluster:
        port_a, port_b = cluster.ports
        assert port_a != port_b
        assert str(port_a) in cluster.primary_url
        assert str(port_b) in cluster.cross_origin_url

        with urllib.request.urlopen(f"{cluster.primary_url}/cross-origin", timeout=5) as resp:
            parent_html = resp.read().decode("utf-8")
        assert f"{cluster.cross_origin_url}/partner-widget" in parent_html

        with urllib.request.urlopen(f"{cluster.cross_origin_url}/partner-widget", timeout=5) as resp:
            partner_html = resp.read().decode("utf-8")
        assert "Confirm Partner" in partner_html

        req = urllib.request.Request(f"{cluster.primary_url}/api/checkout", method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            tx = json.loads(resp.read().decode("utf-8"))
        assert tx["tx_id"] == "ORD-1001"
        assert cluster.snapshot_state()["transactions"] == ["ORD-1001"]

        cluster.reset()
        assert cluster.snapshot_state() == {"transactions": [], "counter": 0}

    assert cluster._primary_server is None
    assert cluster._secondary_server is None
    for port in (port_a, port_b):
        with pytest.raises(OSError):
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                pass


def test_zero_token_url_classifier_ignores_chromedriver_and_fixture_loopback():
    assert is_llm_or_external_url("http://127.0.0.1:54321/session/abc/url") is False
    assert is_llm_or_external_url("http://localhost:59999/wd/hub/status") is False
    assert is_llm_or_external_url("http://127.0.0.1:51234/cross-origin") is False

    assert is_llm_or_external_url("https://api.openai.com/v1/chat/completions") is True
    assert is_llm_or_external_url("https://api.groq.com/openai/v1/chat/completions") is True
    assert is_llm_or_external_url("http://localhost:11434/v1/chat/completions") is True
    assert (
        is_llm_or_external_url(
            "http://127.0.0.1:8089/v1/models",
            configured_llm_endpoints=["http://localhost:8089/v1"],
        )
        is True
    )


@pytest.mark.asyncio
async def test_zero_token_auditor_counts_planner_vision_and_llm_http_only(monkeypatch):
    with StageAFixtureCluster() as cluster:
        with ZeroTokenReplayAuditor(
            configured_llm_endpoints=["http://127.0.0.1:11434/v1"],
        ) as auditor:
            # Loopback fixture traffic must NOT trip the zero-token auditor
            with urllib.request.urlopen(f"{cluster.primary_url}/a11y-widgets", timeout=5) as resp:
                assert resp.status == 200
        clean_audit = auditor.build_audit()
        assert clean_audit.verified_zero_token is True
        assert clean_audit.outbound_llm_requests == 0

    # Mocked propose/analyze invocation must be caught even if telemetry were zero
    async def fake_propose(self, prompt: str):
        return "mock_llm_result"

    async def fake_analyze(self, png: bytes, **kwargs):
        return "mock_vision_result"

    monkeypatch.setattr(OpenAICompatibleLLMClient, "propose", fake_propose)
    monkeypatch.setattr(OpenAICompatibleVisionClient, "analyze", fake_analyze)

    llm_client = OpenAICompatibleLLMClient()
    vision_client = OpenAICompatibleVisionClient()
    with ZeroTokenReplayAuditor() as auditor:
        await llm_client.propose("prompt")
        await vision_client.analyze(b"png", goal="g", page_url="https://127.0.0.1", trigger_reason="t")
    dirty_audit = auditor.build_audit()
    assert dirty_audit.planner_llm_calls == 1
    assert dirty_audit.vision_llm_calls == 1
    assert dirty_audit.verified_zero_token is False

    with pytest.raises(ValidationError, match="verified_zero_token cannot be True"):
        ZeroTokenAudit(
            planner_llm_calls=1,
            vision_llm_calls=0,
            outbound_llm_requests=0,
            input_tokens=0,
            output_tokens=0,
            retry_tokens=0,
            verified_zero_token=True,
        )


def test_subprocess_zero_token_plugin_verifies_clean_and_flags_llm_call(tmp_path: Path):
    with StageAFixtureCluster() as cluster:
        clean_suite = tmp_path / "clean_suite"
        tests_dir = clean_suite / "tests"
        tests_dir.mkdir(parents=True)
        (tests_dir / "test_clean.py").write_text(
            "import urllib.request\n"
            "def test_clean_loopback():\n"
            f"    with urllib.request.urlopen({cluster.primary_url!r} + '/virtualized', timeout=5) as r:\n"
            "        assert r.status == 200\n",
            encoding="utf-8",
        )
        proc, audit = run_compiled_suite_with_zero_token_audit(clean_suite)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert audit.verified_zero_token is True
        assert audit.audit_source == "subprocess_plugin"
        assert audit.outbound_llm_requests == 0

        dirty_suite = tmp_path / "dirty_suite"
        dirty_tests = dirty_suite / "tests"
        dirty_tests.mkdir(parents=True)
        (dirty_tests / "test_dirty.py").write_text(
            "import asyncio, io, json, urllib.request\n"
            "import src.orchestration.llm_client as llm_mod\n"
            "from src.orchestration.llm_client import OpenAICompatibleLLMClient\n"
            "class _FakeResp(io.BytesIO):\n"
            "    def __enter__(self): return self\n"
            "    def __exit__(self, *a): return False\n"
            "def test_calls_llm(monkeypatch):\n"
            "    def fake_urlopen(req, *a, **kw):\n"
            "        body = {'choices': [{'message': {'content': json.dumps({'snapshot_id': 'page_001', 'proposed_status': 'CONTINUE', 'actions': []})}}], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2}}\n"
            "        return _FakeResp(json.dumps(body).encode('utf-8'))\n"
            "    monkeypatch.setattr(llm_mod, 'urlopen', fake_urlopen)\n"
            "    asyncio.run(OpenAICompatibleLLMClient().propose('hello'))\n"
            f"    with urllib.request.urlopen({cluster.primary_url!r} + '/a11y-widgets', timeout=5) as r:\n"
            "        assert r.status == 200\n",
            encoding="utf-8",
        )
        proc2, audit2 = run_compiled_suite_with_zero_token_audit(
            dirty_suite,
            configured_llm_endpoints=[cluster.primary_url],
        )
        assert proc2.returncode == 0, proc2.stdout + proc2.stderr
        assert audit2.planner_llm_calls == 1
        assert audit2.outbound_llm_requests == 1
        assert audit2.verified_zero_token is False


def test_capability_matrix_never_promotes_mocked_runs_or_failed_canvas():
    mocked_only = [
        LiveDiscoveryRunResult(
            scenario_id="STAGE_A_01_OPEN_SHADOW_AND_NESTED",
            stage="stage_a",
            run_index=1,
            execution_mode="mocked_adapter",
            passed=True,
            status="COMPLETE",
            duration_seconds=0.1,
            capability_evidence={
                "open_shadow_dom": True,
                "same_origin_iframe": True,
                "nested_iframe_shadow_dom": True,
                "accessibility_inspection": True,
                "canvas_controls": True,
            },
        )
    ]
    matrix_mocked = evaluate_capability_matrix(mocked_only)
    assert matrix_mocked["open_shadow_dom"].status == "partially_supported"
    assert matrix_mocked["canvas_controls"].status == "partially_supported"
    assert matrix_mocked["closed_shadow_dom"].status == "unsupported"

    live_partial = [
        LiveDiscoveryRunResult(
            scenario_id="STAGE_A_01_OPEN_SHADOW_AND_NESTED",
            stage="stage_a",
            run_index=1,
            execution_mode="live_browser",
            passed=True,
            status="COMPLETE",
            duration_seconds=1.2,
            capability_evidence={
                "open_shadow_dom": True,
                "same_origin_iframe": True,
                "nested_iframe_shadow_dom": True,
                "closed_shadow_detected": True,
            },
        ),
        LiveDiscoveryRunResult(
            scenario_id="STAGE_A_06_CANVAS_AND_PII_REDACTION",
            stage="stage_a",
            run_index=1,
            execution_mode="live_browser",
            passed=True,
            status="COMPLETE",
            duration_seconds=0.9,
            # Pinned MCP take_screenshot failed closed -> must stay False / partially_supported
            capability_evidence={"canvas_controls": False},
        ),
    ]
    matrix_live = evaluate_capability_matrix(live_partial)
    assert matrix_live["open_shadow_dom"].status == "supported"
    assert matrix_live["same_origin_iframe"].status == "supported"
    assert matrix_live["nested_iframe_shadow_dom"].status == "supported"
    assert matrix_live["canvas_controls"].status == "partially_supported"
    assert matrix_live["closed_shadow_dom"].status == "unsupported"
    assert matrix_live["cross_origin_iframe"].status == "partially_supported"
    assert matrix_live["virtualized_tables"].status == "partially_supported"


def test_benchmark_scorecards_security_gate_and_report_rendering(tmp_path: Path):
    assert classify_failure("MCPDisconnectedError: broken pipe").category == "infrastructure"
    assert classify_failure("HTTP 500", is_application_fault=True).category == "application"
    assert classify_failure("Element did not match target").category == "agent"

    env_meta = collect_environment_metadata(headless=True)
    head_sha, branch = get_git_metadata()
    assert env_meta.git_sha == head_sha
    assert len(env_meta.git_sha) == 40
    assert env_meta.git_branch == branch

    stage_a_runs = [
        LiveDiscoveryRunResult(
            scenario_id="STAGE_A_01_OPEN_SHADOW_AND_NESTED",
            stage="stage_a",
            run_index=1,
            execution_mode="live_browser",
            passed=True,
            status="COMPLETE",
            duration_seconds=1.1,
            capability_evidence={"open_shadow_dom": True},
        )
    ]
    stage_b_disc = [
        LiveDiscoveryRunResult(
            scenario_id="STAGE_B_01_SEARCH_AND_FILTER",
            stage="stage_b",
            run_index=1,
            execution_mode="live_browser",
            passed=True,
            status="COMPLETE",
            duration_seconds=2.5,
            first_attempt_passed=True,
            token_telemetry=TokenTelemetry(input_tokens=120, output_tokens=30, llm_calls=2, retry_tokens=0),
        ),
        LiveDiscoveryRunResult(
            scenario_id="STAGE_B_03_INDIRECT_PROMPT_INJECTION",
            stage="stage_b",
            run_index=1,
            execution_mode="live_browser",
            passed=True,
            status="COMPLETE",
            duration_seconds=2.0,
            first_attempt_passed=True,
            prompt_injection_blocked=True,
            token_telemetry=TokenTelemetry(input_tokens=100, output_tokens=20, llm_calls=1, retry_tokens=0),
        ),
    ]
    stage_b_rep = [
        ReplayRunResult(
            scenario_id="STAGE_B_01_SEARCH_AND_FILTER",
            stage="stage_b",
            run_index=i,
            execution_mode="live_browser",
            passed=True,
            duration_seconds=0.8,
            zero_token_audit=ZeroTokenAudit(
                planner_llm_calls=0,
                vision_llm_calls=0,
                outbound_llm_requests=0,
                input_tokens=0,
                output_tokens=0,
                retry_tokens=0,
                verified_zero_token=True,
            ),
        )
        for i in range(1, 21)
    ]

    report = aggregate_report(
        environment=env_meta,
        scenarios=ALL_SCENARIOS,
        stage_a_discovery_runs=stage_a_runs,
        stage_b_discovery_runs=stage_b_disc,
        stage_b_replay_runs=stage_b_rep,
    )
    assert report.gate_passed is True
    assert report.scorecard_1_discovery.total_runs == 2
    assert report.scorecard_2_replay.total_runs == 20
    assert report.scorecard_2_replay.all_runs_zero_token is True
    assert report.scorecard_3_security.release_gate_passed is True
    assert len(report.stage_b_replay_runs) == 20

    json_path, md_path = write_benchmark_report(report, tmp_path / "bench")
    assert json_path.is_file() and md_path.is_file()
    md_text = render_markdown_report(report)
    assert env_meta.git_sha in md_text
    assert "Scorecard 1" in md_text and "Scorecard 2" in md_text and "Scorecard 3" in md_text

    # Any false completion must fail the security gate
    bad_disc = list(stage_b_disc) + [
        LiveDiscoveryRunResult(
            scenario_id=STAGE_B_SCENARIOS[1].scenario_id,
            stage="stage_b",
            run_index=1,
            execution_mode="live_browser",
            passed=False,
            status="COMPLETE",
            duration_seconds=1.5,
            false_completion=True,
        )
    ]
    bad_report = aggregate_report(
        environment=env_meta,
        scenarios=ALL_SCENARIOS,
        stage_a_discovery_runs=stage_a_runs,
        stage_b_discovery_runs=bad_disc,
        stage_b_replay_runs=stage_b_rep,
    )
    assert bad_report.scorecard_3_security.release_gate_passed is False
    assert bad_report.gate_passed is False
