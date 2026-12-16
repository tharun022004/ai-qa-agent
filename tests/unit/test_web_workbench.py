from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.web import app as app_module
import src.web.service as web_service_module
from src.models.action_log import TokenTelemetry
from src.web.schemas import ReplayRequest, RunCreateRequest
from src.web.service import WorkbenchError, WorkbenchService


SECRET = "workbench-secret-value-90f2"
API_KEY = "workbench-api-key-value-44ac"


class FakeStream:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines = list(lines)

    async def readline(self) -> bytes:
        await asyncio.sleep(0)
        return self.lines.pop(0) if self.lines else b""


class FakeProcess:
    def __init__(self, output: str = "1 passed in 0.01s\n") -> None:
        self.stdout = FakeStream([output.encode("utf-8")])
        self.stderr = FakeStream([])
        self.returncode: int | None = None
        self.killed = False

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


def _action_log(run: Any) -> dict[str, Any]:
    return {
        "execution_id": run.run_id,
        "test_name": run.test_name,
        "status": "COMPLETE",
        "start_url": run.safe_start_url,
        "steps": [
            {
                "step_id": 1,
                "snapshot_id": "snap-home",
                "page_url": "https://www.saucedemo.com/",
                "action": "click",
                "locator": {
                    "type": "xpath",
                    "value": "//*[@id='catalog-link']",
                    "stability_score": "HIGH",
                    "rule_tier": 1,
                },
                "execution_status": "success",
                "verification_status": "passed",
                "retry_count": 0,
                "timestamp": "2026-01-01T00:00:00Z",
                "error_category": None,
                "error_reason": None,
                "value_ref": None,
                "value": None,
            },
            {
                "step_id": 2,
                "snapshot_id": "snap-catalog",
                "page_url": "https://www.saucedemo.com/catalog",
                "action": "click",
                "locator": {
                    "type": "xpath",
                    "value": "//button[@id='add']",
                    "stability_score": "MEDIUM",
                    "rule_tier": 6,
                },
                "execution_status": "success",
                "verification_status": "passed",
                "retry_count": 0,
                "timestamp": "2026-01-01T00:00:01Z",
                "error_category": None,
                "error_reason": SECRET,
                "value_ref": None,
                "value": None,
            },
        ],
        "assertions": [],
        "token_telemetry": {
            "input_tokens": 120,
            "output_tokens": 22,
            "llm_calls": 2,
            "retry_tokens": 4,
        },
        "workflow_id": run.test_name,
    }


def _write_compiled_suite(
    service: WorkbenchService,
    run: Any,
) -> None:
    root = service._run_directory(run.run_id)
    (root / "pages").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pages" / "HomePage.py").write_text(
        f"class HomePage:\n    message = {SECRET!r}\n",
        encoding="utf-8",
    )
    (root / "pages" / "CatalogPage.py").write_text(
        "class CatalogPage:\n    pass\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_catalog.py").write_text(
        "def test_catalog():\n    assert True\n",
        encoding="utf-8",
    )
    (root / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    (root / "workflow_ir.json").write_text(
        json.dumps({
            "steps": [
                {"step_id": 1, "page": "HomePage"},
                {"step_id": 2, "page": "CatalogPage"},
            ],
            "locators": [
                {
                    "page": "HomePage",
                    "type": "xpath",
                    "value": "//*[@id='catalog-link']",
                    "locator_ref": "element_1",
                },
                {
                    "page": "HomePage",
                    "component": "SharedUiComponent",
                    "type": "xpath",
                    "value": "//button[@id='add']",
                    "locator_ref": "element_2",
                },
            ],
        }),
        encoding="utf-8",
    )
    action_path = service._action_log_path(run.run_id)
    action_path.parent.mkdir(parents=True, exist_ok=True)
    safe_log = service._redact_data(run, _action_log(run))
    action_path.write_text(json.dumps(safe_log), encoding="utf-8")
    service._redact_suite_files(run, root)
    run.status = "COMPLETE"
    run.telemetry = {
        "input_tokens": 120,
        "output_tokens": 22,
        "llm_calls": 2,
        "retry_tokens": 4,
    }
    service._emit(run, "complete", {
        "status": "COMPLETE",
        "message": "Workflow compiled and validated",
    })


def make_service(
    root: Path,
    subprocess_factory: Any | None = None,
) -> WorkbenchService:
    holder: dict[str, WorkbenchService] = {}

    async def executor(run: Any) -> None:
        service = holder["service"]
        await asyncio.sleep(0)
        _write_compiled_suite(service, run)

    service = WorkbenchService(
        project_root=root,
        discovery_executor=executor,
        subprocess_factory=subprocess_factory,
    )
    holder["service"] = service
    return service


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    service = make_service(tmp_path)
    monkeypatch.setattr(app_module, "service", service)
    with TestClient(app_module.app) as test_client:
        yield test_client, service


def create_run(client: TestClient, **overrides: Any) -> str:
    payload: dict[str, Any] = {
        "start_url": "https://www.saucedemo.com/",
        "test_name": "catalog_workflow",
        "steps": ["Open catalog", "Add the product"],
        "expected_assertions": ["Product is visible"],
        "secrets": {"QA_PASSWORD": SECRET},
        "llm_api_key": API_KEY,
    }
    payload.update(overrides)
    response = client.post("/api/runs", json=payload)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def wait_for_run(client: TestClient, run_id: str) -> dict[str, Any]:
    for _ in range(50):
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        result = response.json()
        if result["status"] not in {"QUEUED", "RUNNING"}:
            return result
    pytest.fail("The mocked discovery run did not finish")


def test_page_wise_xpath_grouping_and_files_endpoints(client):
    test_client, _service = client
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)

    response = test_client.get(f"/api/runs/{run_id}/xpaths")
    assert response.status_code == 200
    groups = response.json()
    assert [group["page_object"] for group in groups] == [
        "HomePage",
        "CatalogPage",
    ]
    assert groups[0]["items"][0] == {
        "element_ref": "element_1",
        "step_id": 1,
        "action": "click",
        "xpath": "//*[@id='catalog-link']",
        "stability_score": "HIGH",
        "rule_tier": 1,
        "verification_status": "passed",
    }
    assert groups[1]["page_url"] == "https://www.saucedemo.com/catalog"
    assert groups[1]["items"][0]["element_ref"] == "element_2"

    files = test_client.get(f"/api/runs/{run_id}/files")
    assert files.status_code == 200
    paths = {item["path"] for item in files.json()}
    assert {
        "pages/HomePage.py",
        "pages/CatalogPage.py",
        "tests/test_catalog.py",
        "conftest.py",
        "workflow_ir.json",
    } <= paths

    viewed = test_client.get(
        f"/api/runs/{run_id}/files/pages/HomePage.py"
    )
    assert viewed.status_code == 200
    assert SECRET not in viewed.text
    assert "[REDACTED]" in viewed.json()["content"]

    action_log_response = test_client.get(f"/api/runs/{run_id}/action-log")
    assert action_log_response.status_code == 200
    assert SECRET not in action_log_response.text

    archive = test_client.get(f"/api/runs/{run_id}/download")
    assert archive.status_code == 200
    with zipfile.ZipFile(BytesIO(archive.content)) as zipped:
        assert "pages/HomePage.py" in zipped.namelist()
        assert SECRET.encode() not in zipped.read("pages/HomePage.py")


def test_xpaths_fall_back_to_action_log_when_ir_is_missing(client):
    test_client, service = client
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)
    (service._run_directory(run_id) / "workflow_ir.json").unlink()

    response = test_client.get(f"/api/runs/{run_id}/xpaths")

    assert response.status_code == 200
    groups = response.json()
    assert [group["page_object"] for group in groups] == [
        "HomePage",
        "CatalogPage",
    ]
    assert [group["page_url"] for group in groups] == [
        "https://www.saucedemo.com/",
        "https://www.saucedemo.com/catalog",
    ]
    assert [group["items"][0]["xpath"] for group in groups] == [
        "//*[@id='catalog-link']",
        "//button[@id='add']",
    ]
    assert [group["items"][0]["element_ref"] for group in groups] == ["", ""]


def test_xpaths_returns_empty_list_until_action_log_exists(client):
    test_client, service = client
    service._discovery_executor = lambda _run: None
    run_id = create_run(test_client)

    response = test_client.get(f"/api/runs/{run_id}/xpaths")

    assert response.status_code == 200
    assert response.json() == []



@pytest.mark.parametrize(
    "relative_path",
    [
        "../outside.txt",
        "%2e%2e%2foutside.txt",
        "%252e%252e%252foutside.txt",
        "C%3A%5Coutside.txt",
        "%2Foutside.txt",
    ],
)
def test_generated_file_endpoint_rejects_traversal(client, relative_path: str):
    test_client, _service = client
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)
    response = test_client.get(
        f"/api/runs/{run_id}/files/{relative_path}",
    )
    assert response.status_code in {400, 403, 404}


def test_file_endpoint_rejects_symlink_escape(client, tmp_path: Path):
    test_client, service = client
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)
    target = tmp_path / "outside"
    target.mkdir()
    (target / "outside.txt").write_text("outside", encoding="utf-8")
    root = service._run_directory(run_id)
    link = root / "outside-link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        junction = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        if junction.returncode != 0:
            pytest.skip("Symlink and junction creation are not available")
    try:
        response = test_client.get(
            f"/api/runs/{run_id}/files/outside-link/outside.txt",
        )
        assert response.status_code == 403
    finally:
        if link.exists():
            os.rmdir(link)


def test_api_responses_and_saved_artifacts_never_expose_secret_values(client):
    test_client, service = client
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)

    checked_responses = [
        test_client.get("/api/runs"),
        test_client.get(f"/api/runs/{run_id}"),
        test_client.get(f"/api/runs/{run_id}/files"),
        test_client.get(f"/api/runs/{run_id}/xpaths"),
        test_client.get(f"/api/runs/{run_id}/action-log"),
        test_client.get(f"/api/runs/{run_id}/files/tests/test_catalog.py"),
        test_client.get(f"/api/runs/{run_id}/download"),
    ]
    for response in checked_responses:
        assert SECRET not in response.text
        assert API_KEY not in response.text

    persisted_files = [
        *service.log_root.glob("*.json"),
        *service._run_directory(run_id).rglob("*"),
    ]
    for path in persisted_files:
        if path.is_file():
            contents = path.read_bytes()
            assert SECRET.encode() not in contents
            assert API_KEY.encode() not in contents

    assert service.get_run(run_id)["required_secret_keys"] == ["QA_PASSWORD"]
    assert service.get_run(run_id)["available_secret_keys"] == ["QA_PASSWORD"]


def test_secret_value_used_as_run_name_is_redacted_in_responses_and_metadata(client):
    test_client, service = client
    run_id = create_run(test_client, test_name=SECRET)
    detail = wait_for_run(test_client, run_id)
    assert SECRET not in json.dumps(detail)
    assert detail["test_name"] == "[REDACTED]"
    metadata = service._meta_path(run_id).read_text(encoding="utf-8")
    assert SECRET not in metadata


def test_discovery_request_validation_does_not_echo_submitted_secret(client):
    test_client, _service = client
    response = test_client.post(
        "/api/runs",
        json={
            "start_url": "https://www.saucedemo.com/",
            "steps": [],
            "llm_api_key": API_KEY,
            "unknown": SECRET,
        },
    )
    assert response.status_code == 422
    assert SECRET not in response.text
    assert API_KEY not in response.text
    assert response.json() == {"detail": "Invalid request payload"}


def test_run_lifecycle_and_presets(client):
    test_client, _service = client
    presets = test_client.get("/api/presets")
    assert presets.status_code == 200
    assert any(item["id"] == "saucedemo_workflow" for item in presets.json())
    assert all("secret_values" not in item for item in presets.json())

    run_id = create_run(test_client, test_name="")
    run = wait_for_run(test_client, run_id)
    assert run["status"] == "COMPLETE"
    assert run["test_name"] == "www_saucedemo_com"
    assert run["telemetry"] == {
        "input_tokens": 120,
        "output_tokens": 22,
        "llm_calls": 2,
        "retry_tokens": 4,
    }
    runs = test_client.get("/api/runs").json()
    assert runs[0]["run_id"] == run_id
    events = test_client.get(f"/api/runs/{run_id}/events")
    assert events.status_code == 200
    assert "event: complete" in events.text


def test_failed_run_telemetry_is_synced_from_action_log(client):
    test_client, service = client

    async def fail_after_action_log(run: Any) -> None:
        action_path = service._action_log_path(run.run_id)
        action_path.parent.mkdir(parents=True, exist_ok=True)
        log_data = _action_log(run)
        log_data["status"] = "FAIL"
        log_data["token_telemetry"] = {
            "input_tokens": 91,
            "output_tokens": 27,
            "llm_calls": 5,
            "retry_tokens": 13,
        }
        action_path.write_text(
            json.dumps(service._redact_data(run, log_data)),
            encoding="utf-8",
        )
        raise RuntimeError("Discovery failed after logging")

    service._discovery_executor = fail_after_action_log
    run_id = create_run(test_client)
    detail = wait_for_run(test_client, run_id)
    expected = {
        "input_tokens": 91,
        "output_tokens": 27,
        "llm_calls": 5,
        "retry_tokens": 13,
    }

    assert detail["status"] == "FAIL"
    assert detail["telemetry"] == expected
    metadata = json.loads(service._meta_path(run_id).read_text(encoding="utf-8"))
    assert metadata["telemetry"] == expected


def test_domain_scope_is_per_run_and_cannot_widen_trusted_config(
    tmp_path: Path,
):
    settings_path = Path(__file__).parents[2] / "config" / "settings.py"
    locator_rules_path = Path(__file__).parents[2] / "config" / "locator_rules.json"
    before = (settings_path.read_bytes(), locator_rules_path.read_bytes())
    service = WorkbenchService(
        project_root=tmp_path,
        discovery_executor=lambda _run: None,
    )
    request = RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        steps=["Open catalog"],
        extra_allowed_domains=["demowebshop.tricentis.com"],
    )
    async def create_scoped_run():
        run = service.create_run(request)
        await run.discovery_task
        return run

    run = asyncio.run(create_scoped_run())
    assert run.allowed_domains == [
        "demowebshop.tricentis.com",
        "www.saucedemo.com",
    ]

    with pytest.raises(WorkbenchError) as error:
        service.create_run(RunCreateRequest(
            start_url="https://www.saucedemo.com/",
            steps=["Open catalog"],
            extra_allowed_domains=["attacker.example"],
        ))
    assert error.value.status_code == 403
    with pytest.raises(WorkbenchError) as untrusted_start:
        service.create_run(RunCreateRequest(
            start_url="https://attacker.example/",
            steps=["Open catalog"],
        ))
    assert untrusted_start.value.status_code == 403
    assert (settings_path.read_bytes(), locator_rules_path.read_bytes()) == before


def test_replay_is_zero_token_and_scopes_headless_and_secrets_to_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    captured: dict[str, Any] = {}

    async def subprocess_factory(*command: str, **kwargs: Any) -> FakeProcess:
        captured["command"] = command
        captured["env"] = dict(kwargs["env"])
        return FakeProcess(f"pytest echoed {SECRET}\n")

    service = make_service(tmp_path, subprocess_factory)
    from fastapi.testclient import TestClient

    previous_service = app_module.service
    app_module.service = service
    monkeypatch.delenv("QA_PASSWORD", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", API_KEY)
    try:
        with TestClient(app_module.app) as test_client:
            run_id = create_run(test_client)
            wait_for_run(test_client, run_id)
            response = test_client.post(
                f"/api/runs/{run_id}/replay",
                json={"visible_browser": True, "developer_confirmed": True},
            )
            assert response.status_code == 202
            result = response.json()
            assert result["replay_status"] == "QUEUED"
            for _ in range(50):
                detail = test_client.get(f"/api/runs/{run_id}").json()
                if detail["replay_status"] not in {"QUEUED", "RUNNING"}:
                    break
            assert detail["replay_status"] == "PASS"
            assert captured["command"][:3] == (
                sys.executable,
                "-m",
                "pytest",
            )
            assert captured["env"]["AI_QA_HEADLESS"] == "0"
            assert captured["env"]["AI_QA_DEMO_HOLD_SECONDS"] == "2"
            assert captured["env"]["QA_PASSWORD"] == SECRET
            assert captured["env"].get("OPENAI_API_KEY") is None
            assert API_KEY not in captured["env"].values()
            assert "QA_PASSWORD" not in __import__("os").environ
            replay_events = test_client.get(
                f"/api/runs/{run_id}/replay/events",
            )
            assert "event: replay_complete" in replay_events.text
            assert SECRET not in replay_events.text
            assert SECRET not in json.dumps(service.get_run(run_id))
            assert "[REDACTED]" in "".join(service.runs[run_id].replay_output)
            assert detail["telemetry"]["input_tokens"] == 120
    finally:
        app_module.service = previous_service


def test_headless_replay_uses_ai_qa_headless_one(client):
    test_client, service = client
    captured: dict[str, Any] = {}

    async def factory(*command: str, **kwargs: Any) -> FakeProcess:
        captured.update(command=command, env=dict(kwargs["env"]))
        return FakeProcess(f"pytest echoed {SECRET}\n")

    service._subprocess_factory = factory
    run_id = create_run(test_client)
    wait_for_run(test_client, run_id)
    service.runs[run_id].secret_values.clear()
    response = test_client.post(
        f"/api/runs/{run_id}/replay",
        json={
            "visible_browser": False,
            "secrets": {"QA_PASSWORD": SECRET},
        },
    )
    assert response.status_code == 202
    for _ in range(50):
        if service.get_run(run_id)["replay_status"] == "PASS":
            break
    assert service.get_run(run_id)["replay_status"] == "PASS"
    assert captured["env"]["AI_QA_HEADLESS"] == "1"
    assert captured["env"]["AI_QA_DEMO_HOLD_SECONDS"] == "0"
    events = test_client.get(f"/api/runs/{run_id}/replay/events")
    assert SECRET not in events.text
    assert "[REDACTED]" in "".join(service.runs[run_id].replay_output)


@pytest.mark.asyncio
async def test_headed_discovery_is_scoped_to_its_browser_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    observed_headed: list[bool] = []

    class BrowserStub:
        def __init__(self, **kwargs: Any) -> None:
            observed_headed.append(kwargs["headed"])

    class OrchestratorStub:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, workflow: Any) -> Any:
            return SimpleNamespace(
                status="FAIL",
                token_telemetry=TokenTelemetry(),
            )

    monkeypatch.setattr(web_service_module, "SeleniumMCPClient", BrowserStub)
    monkeypatch.setattr(web_service_module, "Orchestrator", OrchestratorStub)
    service = WorkbenchService(project_root=tmp_path)
    headed = service.create_run(RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        test_name="headed_discovery",
        steps=["Open inventory"],
        headed_discovery=True,
    ))
    await headed.discovery_task
    headless = service.create_run(RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        test_name="headless_discovery",
        steps=["Open inventory"],
        headed_discovery=False,
    ))
    await headless.discovery_task

    assert observed_headed == [True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_during_wait,expected_status",
    [(False, "TIMEOUT"), (True, "FAIL")],
)
async def test_replay_timeout_terminates_process_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_during_wait: bool,
    expected_status: str,
):
    class TimeoutProcess(FakeProcess):
        pid = 12345

        async def wait(self) -> int:
            if self.killed:
                self.returncode = -9
                return self.returncode
            if error_during_wait:
                raise RuntimeError("replay process wait failed")
            await asyncio.sleep(10)
            self.returncode = 0
            return self.returncode

    process = TimeoutProcess()

    async def factory(*command: str, **kwargs: Any) -> TimeoutProcess:
        return process

    service = make_service(tmp_path, factory)
    run = service.create_run(RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        steps=["Open inventory"],
    ))
    await run.discovery_task
    run.status = "COMPLETE"
    terminated: list[Any] = []

    async def terminate_tree(target: Any) -> None:
        terminated.append(target)
        target.killed = True
        target.returncode = -9

    monkeypatch.setattr(web_service_module, "REPLAY_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(service, "_terminate_process_tree", terminate_tree)
    replay = service.start_replay(
        run.run_id,
        ReplayRequest(developer_confirmed=True),
    )
    await replay.replay_task

    assert replay.replay_status == expected_status
    assert terminated == [process]
    assert process.killed is True


def test_root_serves_static_single_page_workbench(client):
    test_client, _service = client
    root = test_client.get("/")
    assert root.status_code == 200
    assert "AI QA Agent Workbench" in root.text
    assert test_client.get("/static/app.js").status_code == 200
    assert test_client.get("/static/styles.css").status_code == 200


def test_headed_replay_requires_developer_confirmation_and_enforces_egress_rules(
    tmp_path: Path,
):
    captured: dict[str, Any] = {}

    async def factory(*command: str, **kwargs: Any) -> FakeProcess:
        captured["command"] = command
        captured["env"] = dict(kwargs["env"])
        return FakeProcess("1 passed\n")

    service = make_service(tmp_path, factory)
    previous = app_module.service
    app_module.service = service
    try:
        with TestClient(app_module.app) as test_client:
            run_id = create_run(test_client)
            wait_for_run(test_client, run_id)

            rejected = test_client.post(
                f"/api/runs/{run_id}/replay",
                json={"visible_browser": True, "developer_confirmed": False},
            )
            assert rejected.status_code == 403

            approved = test_client.post(
                f"/api/runs/{run_id}/replay",
                json={"visible_browser": True, "developer_confirmed": True},
            )
            assert approved.status_code == 202
            for _ in range(50):
                if test_client.get(f"/api/runs/{run_id}").json()["replay_status"] == "PASS":
                    break
            assert captured["env"]["AI_QA_ALLOWED_DOMAINS"] == "www.saucedemo.com"
            assert "MAP * ~NOTFOUND" in captured["env"]["AI_QA_HOST_RESOLVER_RULES"]
            assert "EXCLUDE www.saucedemo.com" in captured["env"]["AI_QA_HOST_RESOLVER_RULES"]
            assert captured["env"]["AI_QA_PROXY_PAC_URL"].startswith(
                "data:application/x-ns-proxy-autoconfig;base64,"
            )
    finally:
        app_module.service = previous


def test_container_replay_fails_closed_without_docker_and_runs_isolated_when_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    service = make_service(tmp_path)
    previous = app_module.service
    app_module.service = service
    try:
        with TestClient(app_module.app) as test_client:
            run_id = create_run(test_client)
            wait_for_run(test_client, run_id)

            monkeypatch.setattr(
                service.container_runner,
                "is_docker_available",
                lambda: (False, "Docker daemon not running on Windows"),
            )
            unavailable = test_client.post(
                f"/api/runs/{run_id}/replay",
                json={"visible_browser": False, "execution_mode": "container"},
            )
            assert unavailable.status_code == 503
            assert "Docker" in unavailable.json()["detail"]

            captured: dict[str, Any] = {}

            async def container_factory(*command: str, **kwargs: Any) -> FakeProcess:
                captured["command"] = command
                captured["env"] = dict(kwargs["env"])
                return FakeProcess("1 passed\n")

            service._subprocess_factory = container_factory
            monkeypatch.setattr(
                service.container_runner,
                "is_docker_available",
                lambda: (True, "27.0.0"),
            )
            accepted = test_client.post(
                f"/api/runs/{run_id}/replay",
                json={"visible_browser": False, "execution_mode": "container"},
            )
            assert accepted.status_code == 202
            for _ in range(50):
                if test_client.get(f"/api/runs/{run_id}").json()["replay_status"] == "PASS":
                    break
            assert captured["command"][:2] == ("docker", "run")
            assert "--read-only" in captured["command"]
            assert "OPENAI_API_KEY" not in captured["env"]
    finally:
        app_module.service = previous


@pytest.mark.asyncio
async def test_workbench_async_approval_lifecycle_and_cancellation_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from src.models.action_log import (
        AssertionRecord,
        LocatorMetadata,
        VerifiedActionStep,
        WorkflowExecutionLog,
    )
    from datetime import datetime, timezone

    class ApprovalOrchestratorStub:
        def __init__(self, **kwargs: Any) -> None:
            self.approval_callback = kwargs["approval_callback"]
            self.action_logger = kwargs["action_logger"]
            self.progress_callback = kwargs["progress_callback"]

        async def run(self, workflow: Any) -> Any:
            payload = {
                "run_id": self.action_logger.execution_id,
                "action_hash": "hash-delete-1",
                "step_id": 1,
                "command": "click",
                "operation": "delete",
                "risk_tier": "destructive_irreversible",
                "target_label": "Delete order",
                "page_url": workflow.start_url,
                "expected_impact": "Delete order",
            }
            await self.progress_callback({"event": "approval_required", **payload})
            decision = await self.approval_callback(payload)
            locator = LocatorMetadata(
                type="xpath",
                value="//*[@id='delete-order']",
                stability_score="HIGH",
                rule_tier=3,
            )
            return WorkflowExecutionLog(
                execution_id=self.action_logger.execution_id,
                test_name=workflow.test_name,
                status="COMPLETE" if decision["decision"] == "approved" else "NEED_HUMAN",
                start_url=workflow.start_url,
                steps=[
                    VerifiedActionStep(
                        step_id=1,
                        snapshot_id="page_001",
                        page_url=workflow.start_url,
                        action="click",
                        locator=locator,
                        execution_status="success",
                        verification_status="passed",
                        timestamp=datetime.now(timezone.utc),
                    )
                ],
                assertions=[
                    AssertionRecord(
                        step_id=1,
                        cmd="assert_url",
                        operator="contains",
                        expected="/",
                        actual=workflow.start_url,
                        passed=True,
                        page_url=workflow.start_url,
                    )
                ],
                token_telemetry=TokenTelemetry(),
            )

    monkeypatch.setattr(web_service_module, "SeleniumMCPClient", lambda **kwargs: SimpleNamespace())
    monkeypatch.setattr(web_service_module, "Orchestrator", ApprovalOrchestratorStub)
    monkeypatch.setattr(
        web_service_module.Validator,
        "validate",
        lambda self, ir, out: SimpleNamespace(collected=True),
    )

    service = WorkbenchService(project_root=tmp_path, approval_timeout_seconds=5.0)
    run = service.create_run(RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        steps=["Delete order"],
    ))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if run.pending_approval is not None:
            break
    assert run.status == "WAITING_APPROVAL"
    assert service.get_pending_approval(run.run_id)["pending_approval"]["action_hash"] == "hash-delete-1"

    from src.web.schemas import ApprovalDecisionRequest

    # Reject LLM self-approval
    with pytest.raises(WorkbenchError) as llm_err:
        service.submit_approval(
            run.run_id,
            ApprovalDecisionRequest(action_hash="hash-delete-1", decision="approved", approver_id="llm"),
        )
    assert llm_err.value.status_code == 403

    # Reject mismatched hash
    with pytest.raises(WorkbenchError) as hash_err:
        service.submit_approval(
            run.run_id,
            ApprovalDecisionRequest(action_hash="wrong-hash", decision="approved", approver_id="qa@example.com"),
        )
    assert hash_err.value.status_code == 400

    # Approve cleanly
    submitted = service.submit_approval(
        run.run_id,
        ApprovalDecisionRequest(action_hash="hash-delete-1", decision="approved", approver_id="qa@example.com"),
    )
    assert submitted["decision"] == "approved"
    await run.discovery_task
    assert run.status == "COMPLETE"
    assert run.pending_approval is None
    assert run.approval_future is None

    # Verify cancellation cleanup clears pending approval waiter
    run2 = service.create_run(RunCreateRequest(
        start_url="https://www.saucedemo.com/",
        steps=["Delete order"],
    ))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if run2.pending_approval is not None:
            break
    assert run2.approval_future is not None
    run2.discovery_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run2.discovery_task
    assert run2.pending_approval is None
    assert run2.approval_future is None
