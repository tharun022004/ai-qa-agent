from __future__ import annotations

import asyncio
import ast
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import ValidationError

from config.settings import TrustedSettings, load_settings
from src.browser.locator_engine import LocatorEngine
from src.browser.mcp_client import SeleniumMCPClient
from src.browser.snapshot_manager import SnapshotManager
from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuilder, _page_name
from src.compiler.validator import (
    ContainerIsolationError,
    ContainerReplayRunner,
    Validator,
    build_egress_rules,
)
from src.execution.action_logger import ActionLogger
from src.execution.completion_gate import CompletionGate
from src.execution.policy_engine import (
    PolicyEngine,
    SecretRedactor,
    SecretResolutionError,
)
from src.execution.retry_manager import RetryManager
from src.execution.verifier import Verifier
from src.models.action_log import TokenTelemetry, WorkflowExecutionLog
from src.models.workflow import WorkflowInput
from src.orchestration.llm_client import OpenAICompatibleLLMClient
from src.orchestration.orchestrator import Orchestrator
from src.web.schemas import (
    ApprovalDecisionRequest,
    ReplayRequest,
    RunCreateRequest,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUN_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
ENV_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
REPLAY_TIMEOUT_SECONDS = 180


class WorkbenchError(RuntimeError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class RunPolicyEngine(PolicyEngine):
    def __init__(
        self,
        settings: TrustedSettings,
        secrets: dict[str, str],
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(redactor=redactor, settings=settings)
        self._run_secrets = secrets

    def resolve_secret(self, value_ref: str) -> str:
        if not ENV_KEY_PATTERN.fullmatch(value_ref):
            raise SecretResolutionError(
                "value_ref must be an uppercase environment variable name"
            )
        value = self._run_secrets.get(value_ref)
        if value is None:
            raise SecretResolutionError(
                f"Required secret {value_ref} is not available in this workbench run"
            )
        self.redactor.add(value)
        return value


@dataclass
class RunRecord:
    run_id: str
    test_name: str
    start_url: str
    safe_start_url: str
    created_at: str
    status: str
    telemetry: dict[str, int]
    required_secret_keys: list[str]
    allowed_domains: list[str]
    workflow_data: dict[str, Any]
    llm_base_url: str
    llm_model: str
    llm_fallback_models: list[str]
    headed_discovery: bool
    secret_values: dict[str, str] = field(default_factory=dict, repr=False)
    replay_secret_values: dict[str, str] = field(default_factory=dict, repr=False)
    llm_api_key: str = field(default="", repr=False)
    error_summary: str | None = None
    replay_status: str | None = None
    replay_output: list[str] = field(default_factory=list, repr=False)
    replay_duration_seconds: float | None = None
    replay_start_event_id: int = 0
    events: list[dict[str, Any]] = field(default_factory=list, repr=False)
    event_sequence: int = 0
    discovery_task: asyncio.Task[Any] | None = field(default=None, repr=False)
    replay_task: asyncio.Task[Any] | None = field(default=None, repr=False)
    pending_approval: dict[str, Any] | None = field(default=None, repr=False)
    approval_future: asyncio.Future[dict[str, Any]] | None = field(default=None, repr=False)


class WorkbenchService:
    def __init__(
        self,
        project_root: Path | None = None,
        discovery_executor: Callable[[RunRecord], Any] | None = None,
        subprocess_factory: Callable[..., Any] | None = None,
        container_runner: ContainerReplayRunner | None = None,
        approval_timeout_seconds: float = 300.0,
    ) -> None:
        self.project_root = (project_root or PROJECT_ROOT).resolve()
        self.output_root = self.project_root / "output" / "web_runs"
        self.log_root = self.project_root / "logs" / "web_runs"
        self.runs: dict[str, RunRecord] = {}
        self._lock = asyncio.Lock()
        self._discovery_executor = discovery_executor or self._execute_discovery
        self._subprocess_factory = subprocess_factory or asyncio.create_subprocess_exec
        self.container_runner = container_runner or ContainerReplayRunner()
        self.approval_timeout_seconds = max(0.05, float(approval_timeout_seconds))

    @staticmethod
    def _safe_url(url: str) -> str:
        try:
            parsed = urlsplit(url)
            if not parsed.scheme or not parsed.hostname:
                return "[invalid URL]"
            host = parsed.hostname.lower()
            if ":" in host:
                host = f"[{host}]"
            netloc = host
            if parsed.port is not None:
                netloc += f":{parsed.port}"
            query = "&".join(
                f"{quote(part.partition('=')[0], safe='')}=[REDACTED]"
                for part in parsed.query.split("&")
                if part
            )
            return urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))
        except ValueError:
            return "[invalid URL]"

    @staticmethod
    def _domain(host: str) -> str:
        value = host.strip().rstrip(".").lower()
        if not value or "://" in value or "/" in value or ":" in value:
            raise WorkbenchError(400, "Allowed domains must be hostnames only")
        try:
            return ipaddress.ip_address(value).compressed.lower()
        except ValueError:
            try:
                ascii_host = value.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise WorkbenchError(400, "Allowed domain is invalid") from exc
            labels = ascii_host.split(".")
            if any(
                not label
                or len(label) > 63
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
                for label in labels
            ):
                raise WorkbenchError(400, "Allowed domain is invalid")
            return ascii_host

    @classmethod
    def _normalize_domains(
        cls,
        start_url: str,
        extra: list[str] | str | None,
    ) -> list[str]:
        try:
            parsed = urlsplit(start_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                raise WorkbenchError(400, "start_url must be an HTTP(S) URL")
            if parsed.username is not None or parsed.password is not None:
                raise WorkbenchError(400, "start_url must not contain credentials")
            base_domain = cls._domain(parsed.hostname)
        except ValueError as exc:
            raise WorkbenchError(400, "start_url is invalid") from exc
        trusted_domains = {
            cls._domain(domain)
            for domain in load_settings().allowed_domains
        }
        if base_domain not in trusted_domains:
            raise WorkbenchError(403, "start_url host is not trusted")
        if isinstance(extra, str):
            entries = re.split(r"[\s,]+", extra)
        else:
            entries = extra or []
        domains = {base_domain}
        for item in entries:
            if item.strip():
                domain = cls._domain(item)
                if domain not in trusted_domains:
                    raise WorkbenchError(
                        403,
                        "Extra allowed domain is not in trusted configuration",
                    )
                domains.add(domain)
        return sorted(domains)

    @staticmethod
    def _slug_from_url(start_url: str) -> str:
        host = urlsplit(start_url).hostname or "web-workflow"
        slug = re.sub(r"[^a-z0-9]+", "_", host.lower()).strip("_")
        return slug or "web_workflow"

    @staticmethod
    def _validate_secrets(secrets: dict[str, str]) -> None:
        for key, value in secrets.items():
            if not ENV_KEY_PATTERN.fullmatch(key):
                raise WorkbenchError(
                    400,
                    "Secret keys must be uppercase environment variable names",
                )
            if not value:
                raise WorkbenchError(400, f"Secret value for {key} must not be empty")

    def _run_directory(self, run_id: str) -> Path:
        self._validate_run_id(run_id)
        return (self.output_root / run_id).resolve()

    @staticmethod
    def _validate_run_id(run_id: str) -> None:
        if not RUN_ID_PATTERN.fullmatch(run_id):
            raise WorkbenchError(404, "Run not found")

    def _action_log_path(self, run_id: str) -> Path:
        self._validate_run_id(run_id)
        return self.log_root / f"{run_id}_action_log.json"

    def _meta_path(self, run_id: str) -> Path:
        self._validate_run_id(run_id)
        return self.log_root / f"{run_id}_meta.json"

    def _persist_metadata(self, run: RunRecord) -> None:
        self.log_root.mkdir(parents=True, exist_ok=True)
        metadata = {
            "run_id": run.run_id,
            "test_name": run.test_name,
            "start_url": run.safe_start_url,
            "created_at": run.created_at,
            "status": run.status,
            "telemetry": run.telemetry,
            "required_secret_keys": run.required_secret_keys,
            "allowed_domains": run.allowed_domains,
            "workflow": {
                **run.workflow_data,
                "start_url": run.safe_start_url,
            },
            "llm_base_url": self._safe_url(run.llm_base_url),
            "llm_model": run.llm_model,
            "llm_fallback_models": run.llm_fallback_models,
            "headed_discovery": run.headed_discovery,
            "error_summary": run.error_summary,
            "replay_status": run.replay_status,
            "replay_duration_seconds": run.replay_duration_seconds,
        }
        metadata = self._redact_data(run, metadata)
        self._meta_path(run.run_id).write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _record_from_metadata(self, path: Path) -> RunRecord | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            run_id = str(data["run_id"])
            self._validate_run_id(run_id)
            run = RunRecord(
                run_id=run_id,
                test_name=str(data["test_name"]),
                start_url=str(data.get("start_url", "")),
                safe_start_url=str(data.get("start_url", "")),
                created_at=str(data["created_at"]),
                status=str(data["status"]),
                telemetry={
                    key: int(value)
                    for key, value in data.get("telemetry", {}).items()
                    if key in {"input_tokens", "output_tokens", "llm_calls", "retry_tokens"}
                },
                required_secret_keys=[
                    str(key) for key in data.get("required_secret_keys", [])
                ],
                allowed_domains=[
                    str(domain) for domain in data.get("allowed_domains", [])
                ],
                workflow_data=data.get("workflow", {}),
                llm_base_url=str(data.get("llm_base_url", "")),
                llm_model=str(data.get("llm_model", "")),
                llm_fallback_models=list(data.get("llm_fallback_models", [])),
                headed_discovery=bool(data.get("headed_discovery", False)),
                error_summary=data.get("error_summary"),
                replay_status=data.get("replay_status"),
                replay_duration_seconds=data.get("replay_duration_seconds"),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return run

    def _load_run(self, run_id: str) -> RunRecord:
        self._validate_run_id(run_id)
        run = self.runs.get(run_id)
        if run is not None:
            return run
        path = self._meta_path(run_id)
        if not path.is_file():
            raise WorkbenchError(404, "Run not found")
        run = self._record_from_metadata(path)
        if run is None:
            raise WorkbenchError(404, "Run not found")
        self.runs[run_id] = run
        return run

    def list_runs(self) -> list[dict[str, Any]]:
        records: dict[str, RunRecord] = dict(self.runs)
        if self.log_root.exists():
            for path in self.log_root.glob("*_meta.json"):
                loaded = self._record_from_metadata(path)
                if loaded is not None:
                    records.setdefault(loaded.run_id, loaded)
        return [
            self._public_run(run)
            for run in sorted(
                records.values(),
                key=lambda item: item.created_at,
                reverse=True,
            )
        ]

    def _public_run(self, run: RunRecord) -> dict[str, Any]:
        public = {
            "run_id": run.run_id,
            "test_name": run.test_name,
            "start_url": run.safe_start_url,
            "status": run.status,
            "created_at": run.created_at,
            "telemetry": dict(run.telemetry),
            "required_secret_keys": list(run.required_secret_keys),
        }
        return self._redact_data(run, public)

    def create_run(self, request: RunCreateRequest) -> RunRecord:
        self._validate_secrets(request.secrets)
        if not request.steps or any(not item.strip() for item in request.steps):
            raise WorkbenchError(400, "At least one non-empty workflow step is required")
        if any(not item.strip() for item in request.expected_assertions):
            raise WorkbenchError(400, "Expected assertions must not be empty strings")
        allowed_domains = self._normalize_domains(
            request.start_url,
            request.extra_allowed_domains,
        )
        api_key = request.llm_api_key or os.getenv("OPENAI_API_KEY", "ollama")
        redactor = SecretRedactor([*request.secrets.values(), api_key])
        test_name = request.test_name.strip() or self._slug_from_url(request.start_url)
        test_name = str(redactor.redact(test_name))
        run_id = uuid.uuid4().hex
        workflow_data = {
            "test_name": test_name,
            "start_url": request.start_url,
            "steps": request.steps,
            "value_refs": sorted(request.secrets),
            "expected_assertions": request.expected_assertions,
            "allowed_mutations": [
                item.model_dump() for item in request.allowed_mutations
            ],
        }
        try:
            workflow = WorkflowInput.model_validate(workflow_data)
        except ValidationError as exc:
            raise WorkbenchError(400, "Workflow input failed contract validation") from exc
        run = RunRecord(
            run_id=run_id,
            test_name=workflow.test_name,
            start_url=request.start_url,
            safe_start_url=str(redactor.redact(self._safe_url(request.start_url))),
            created_at=datetime.now(timezone.utc).isoformat(),
            status="QUEUED",
            telemetry={
                "input_tokens": 0,
                "output_tokens": 0,
                "llm_calls": 0,
                "retry_tokens": 0,
            },
            required_secret_keys=sorted(request.secrets),
            allowed_domains=allowed_domains,
            workflow_data=workflow_data,
            llm_base_url=request.llm_base_url,
            llm_model=request.llm_model,
            llm_fallback_models=list(dict.fromkeys(request.llm_fallback_models)),
            headed_discovery=request.headed_discovery,
            secret_values=dict(request.secrets),
            llm_api_key=api_key,
        )
        self.runs[run_id] = run
        self._emit(run, "status", {"status": "QUEUED", "message": "Run queued"})
        self._persist_metadata(run)
        run.discovery_task = asyncio.create_task(self._run_discovery(run))
        return run

    def _emit(
        self,
        run: RunRecord,
        event_type: str,
        data: dict[str, Any],
    ) -> None:
        run.event_sequence += 1
        safe_data = self._redact_data(run, data)
        run.events.append({
            "id": run.event_sequence,
            "event": event_type,
            "data": safe_data,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        if len(run.events) > 2000:
            run.events = run.events[-2000:]

    @staticmethod
    def _redact_data(run: RunRecord, value: Any) -> Any:
        redactor = SecretRedactor([
            *run.secret_values.values(),
            *run.replay_secret_values.values(),
            run.llm_api_key,
        ])
        return redactor.redact(value)

    async def _run_discovery(self, run: RunRecord) -> None:
        async with self._lock:
            run.status = "RUNNING"
            self._emit(run, "status", {
                "status": "RUNNING",
                "message": "AI discovery started",
            })
            self._persist_metadata(run)
            try:
                executor_result = self._discovery_executor(run)
                if asyncio.iscoroutine(executor_result):
                    await executor_result
            except Exception as exc:
                run.status = "FAIL"
                run.error_summary = str(self._redact_data(run, str(exc)))[:500]
                self._emit(run, "error", {
                    "status": run.status,
                    "message": run.error_summary,
                })
            finally:
                # Guardrail #3: always clean up pending approval waiters on cancellation/completion
                if run.approval_future is not None and not run.approval_future.done():
                    run.approval_future.cancel()
                run.approval_future = None
                run.pending_approval = None
            try:
                self._sync_telemetry_from_action_log(run)
            except WorkbenchError as exc:
                run.status = "FAIL"
                run.error_summary = str(exc)
                self._emit(run, "error", {
                    "status": run.status,
                    "message": run.error_summary,
                })
            self._persist_metadata(run)

    async def _execute_discovery(self, run: RunRecord) -> None:
        workflow = WorkflowInput.model_validate(run.workflow_data)
        trusted = load_settings()
        settings = TrustedSettings(
            allowed_domains=run.allowed_domains,
            mcp_server_command=trusted.mcp_server_command,
            timeout_defaults=trusted.timeout_defaults,
        )
        run_dir = self._run_directory(run.run_id)
        action_log_path = self._action_log_path(run.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        redactor = SecretRedactor([*run.secret_values.values(), run.llm_api_key])
        policy = RunPolicyEngine(settings, run.secret_values, redactor)
        snapshots = SnapshotManager()
        locators = LocatorEngine()
        browser = SeleniumMCPClient(
            execution_id=run.run_id,
            locator_engine=locators,
            snapshot_manager=snapshots,
            allowed_domains=run.allowed_domains,
            headed=run.headed_discovery,
        )
        logger = ActionLogger(
            execution_id=run.run_id,
            test_name=run.test_name,
            output_path=action_log_path,
            workflow_id=run.test_name,
            redactor=redactor,
        )
        llm = OpenAICompatibleLLMClient(
            base_url=run.llm_base_url,
            model=run.llm_model,
            api_key=run.llm_api_key,
            redactor=redactor,
            fallback_models=run.llm_fallback_models,
        )

        async def progress(event: dict[str, Any]) -> None:
            event_type = str(event.pop("event", "progress"))
            self._emit(run, event_type, event)

        async def request_human_approval(payload: dict[str, Any]) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            future: asyncio.Future[dict[str, Any]] = loop.create_future()
            safe_payload = self._redact_data(run, dict(payload))
            run.pending_approval = safe_payload
            run.approval_future = future
            run.status = "WAITING_APPROVAL"
            try:
                return await asyncio.wait_for(
                    future,
                    timeout=self.approval_timeout_seconds,
                )
            except asyncio.TimeoutError:
                return {
                    "run_id": run.run_id,
                    "action_hash": safe_payload.get("action_hash", ""),
                    "decision": "rejected",
                    "approver_id": "timeout",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            finally:
                if not future.done():
                    future.cancel()
                run.approval_future = None
                run.pending_approval = None
                if run.status == "WAITING_APPROVAL":
                    run.status = "RUNNING"

        orchestrator = Orchestrator(
            browser=browser,
            snapshot_manager=snapshots,
            locator_engine=locators,
            policy_engine=policy,
            verifier=Verifier(browser),
            retry_manager=RetryManager(),
            completion_gate=CompletionGate(),
            action_logger=logger,
            llm_client=llm,
            progress_callback=progress,
            approval_callback=request_human_approval,
        )
        try:
            log = await orchestrator.run(workflow)
            run.telemetry = log.token_telemetry.model_dump()
            run.status = log.status
            if log.status == "COMPLETE":
                self._emit(run, "status", {
                    "status": "COMPILING",
                    "message": "Building and validating standalone suite",
                })
                ir = IRBuilder().build(log, workflow)
                Compiler().render(ir, run_dir)
                self._redact_suite_files(run, run_dir)
                Validator().validate(ir, run_dir)
                run.status = "COMPLETE"
                self._emit(run, "complete", {
                    "status": "COMPLETE",
                    "message": "Workflow compiled and validated",
                    "telemetry": run.telemetry,
                })
            else:
                self._emit(run, "status", {
                    "status": run.status,
                    "message": f"Discovery ended with {run.status}",
                    "telemetry": run.telemetry,
                })
        except Exception as exc:
            run.status = "FAIL"
            run.error_summary = str(self._redact_data(run, str(exc)))[:500]
            self._emit(run, "error", {
                "status": "FAIL",
                "message": run.error_summary,
                "telemetry": run.telemetry,
            })
    def _sync_telemetry_from_action_log(self, run: RunRecord) -> bool:
        path = self._action_log_path(run.run_id)
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Action log must be a JSON object")
            telemetry = TokenTelemetry.model_validate(
                data.get("token_telemetry", {}),
            ).model_dump()
        except (OSError, json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            raise WorkbenchError(500, "Action log telemetry is invalid") from exc
        changed = telemetry != run.telemetry
        run.telemetry = telemetry
        return changed

    def get_run(self, run_id: str) -> dict[str, Any]:
        run = self._load_run(run_id)
        if self._sync_telemetry_from_action_log(run):
            self._persist_metadata(run)
        response: dict[str, Any] = {
            **self._public_run(run),
            "error_summary": self._redact_data(run, run.error_summary),
            "replay_status": run.replay_status,
            "replay_duration_seconds": run.replay_duration_seconds,
            "available_secret_keys": sorted(run.secret_values),
            "pending_approval": self._redact_data(run, run.pending_approval),
        }
        return response

    def get_pending_approval(self, run_id: str) -> dict[str, Any]:
        run = self._load_run(run_id)
        return {
            "run_id": run.run_id,
            "status": run.status,
            "pending_approval": self._redact_data(run, run.pending_approval),
        }

    def submit_approval(
        self,
        run_id: str,
        request: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        run = self._load_run(run_id)
        if (
            run.pending_approval is None
            or run.approval_future is None
            or run.approval_future.done()
        ):
            raise WorkbenchError(409, "No pending human approval for this run")
        expected_hash = str(run.pending_approval.get("action_hash") or "")
        if request.action_hash != expected_hash:
            raise WorkbenchError(400, "Approval action_hash does not match pending action")
        if not PolicyEngine.is_valid_human_approver(request.approver_id):
            raise WorkbenchError(
                403,
                "Approver identity cannot be empty or an LLM/agent identifier",
            )
        record = {
            "run_id": run.run_id,
            "action_hash": request.action_hash,
            "decision": request.decision,
            "approver_id": request.approver_id.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "operation": str(run.pending_approval.get("operation") or ""),
            "risk_tier": str(run.pending_approval.get("risk_tier") or ""),
            "target_label": str(run.pending_approval.get("target_label") or ""),
        }
        run.approval_future.set_result(record)
        run.pending_approval = None
        run.status = "RUNNING"
        return record

    async def stream_events(
        self,
        run_id: str,
        after: int = 0,
    ) -> AsyncIterator[str]:
        run = self._load_run(run_id)
        cursor = max(0, after)
        if not run.events and run.status not in {"QUEUED", "RUNNING"}:
            data = self._public_run(run)
            data["error_summary"] = self._redact_data(run, run.error_summary)
            yield (
                "event: complete\n"
                f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
            )
            return
        while True:
            pending = [
                event for event in run.events if event["id"] > cursor
            ]
            for event in pending:
                cursor = event["id"]
                yield (
                    f"id: {event['id']}\n"
                    f"event: {event['event']}\n"
                    f"data: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                )
            if run.status not in {"QUEUED", "RUNNING", "WAITING_APPROVAL"}:
                break
            if not pending:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.25)

    def _safe_run_file(self, run_id: str, file_path: str) -> Path:
        root = self._run_directory(run_id).resolve()
        raw = file_path
        decoded = raw
        for _ in range(3):
            from urllib.parse import unquote
            next_value = unquote(decoded)
            if next_value == decoded:
                break
            decoded = next_value
        if (
            not decoded
            or "\\" in decoded
            or Path(decoded).is_absolute()
            or re.match(r"^[A-Za-z]:", decoded)
            or any(part in {"..", ""} for part in decoded.split("/"))
        ):
            raise WorkbenchError(400, "Invalid generated file path")
        target = (root / decoded).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise WorkbenchError(403, "Generated file path is outside the run directory") from exc
        if not target.is_file():
            raise WorkbenchError(404, "Generated file not found")
        return target

    def _redact_suite_files(self, run: RunRecord, root: Path) -> None:
        for path in root.rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8")
                redacted = self._redact_data(run, content)
                if redacted != content:
                    path.write_text(redacted, encoding="utf-8")

    def list_files(self, run_id: str) -> list[dict[str, Any]]:
        root = self._run_directory(run_id)
        if not root.is_dir():
            raise WorkbenchError(404, "Generated suite not found")
        allowed_names = {"conftest.py", "workflow_ir.json"}
        files = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if (
                path.name in allowed_names
                or relative.startswith(("pages/", "components/", "tests/"))
                and path.suffix == ".py"
            ):
                resolved = path.resolve()
                try:
                    resolved.relative_to(root.resolve())
                except ValueError:
                    continue
                files.append({
                    "path": relative,
                    "size": resolved.stat().st_size,
                })
        return sorted(files, key=lambda item: item["path"])

    def read_file(self, run_id: str, file_path: str) -> str:
        path = self._safe_run_file(run_id, file_path)
        run = self._load_run(run_id)
        content = path.read_text(encoding="utf-8")
        return str(self._redact_data(run, content))

    def read_action_log(self, run_id: str) -> dict[str, Any]:
        run = self._load_run(run_id)
        path = self._action_log_path(run_id)
        if not path.is_file():
            raise WorkbenchError(404, "Action log not found")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkbenchError(500, "Action log is unavailable") from exc
        return self._redact_data(run, data)

    def xpaths(self, run_id: str) -> list[dict[str, Any]]:
        self._load_run(run_id)
        action_log_path = self._action_log_path(run_id)
        if not action_log_path.is_file():
            return []
        log_data = self.read_action_log(run_id)
        try:
            log = WorkflowExecutionLog.model_validate(log_data)
        except Exception as exc:
            raise WorkbenchError(422, "Action log does not contain valid locator data") from exc
        ir_data: dict[str, Any] = {}
        ir_path = self._run_directory(run_id) / "workflow_ir.json"
        if ir_path.is_file():
            try:
                safe_ir_path = self._safe_run_file(run_id, "workflow_ir.json")
                loaded_ir = json.loads(safe_ir_path.read_text(encoding="utf-8"))
                if isinstance(loaded_ir, dict):
                    ir_data = loaded_ir
            except (OSError, json.JSONDecodeError, WorkbenchError):
                ir_data = {}
        root = self._run_directory(run_id)
        compiled_page_names: set[str] = set()
        pages_root = root / "pages"
        if pages_root.is_dir():
            for page_path in pages_root.glob("*.py"):
                try:
                    page_path.resolve().relative_to(root.resolve())
                    module = ast.parse(page_path.read_text(encoding="utf-8"))
                except (OSError, SyntaxError, ValueError):
                    continue
                compiled_page_names.update(
                    node.name
                    for node in module.body
                    if isinstance(node, ast.ClassDef)
                )
        ir_locators = ir_data.get("locators", [])
        if not isinstance(ir_locators, list):
            ir_locators = []
        ir_steps = ir_data.get("steps", [])
        if not isinstance(ir_steps, list):
            ir_steps = []
        locators = {
            (
                str(locator.get("page", "")),
                str(locator.get("type", "")),
                str(locator.get("value", "")),
            ): str(locator.get("locator_ref", ""))
            for locator in ir_locators
            if isinstance(locator, dict)
        }
        shared_locators = {
            (
                str(locator.get("type", "")),
                str(locator.get("value", "")),
            ): str(locator.get("locator_ref", ""))
            for locator in ir_locators
            if isinstance(locator, dict)
        }
        step_pages = {
            step["step_id"]: str(step.get("page", ""))
            for step in ir_steps
            if isinstance(step, dict) and isinstance(step.get("step_id"), int)
        }
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for step in log.steps:
            page_url = step.page_url
            page_name = step_pages.get(step.step_id) or _page_name(page_url)
            if compiled_page_names and page_name not in compiled_page_names:
                page_name = _page_name(page_url)
            ref = locators.get(
                (page_name, step.locator.type, step.locator.value),
                shared_locators.get((step.locator.type, step.locator.value), ""),
            )
            groups.setdefault((page_name, page_url), []).append({
                "element_ref": ref,
                "step_id": step.step_id,
                "action": step.action,
                "xpath": step.locator.value,
                "stability_score": step.locator.stability_score,
                "rule_tier": step.locator.rule_tier,
                "verification_status": step.verification_status,
            })
        return [
            {
                "page_object": page_name,
                "page_url": page_url,
                "items": items,
            }
            for (page_name, page_url), items in groups.items()
        ]

    def make_zip(self, run_id: str) -> bytes:
        root = self._run_directory(run_id)
        if not root.is_dir():
            raise WorkbenchError(404, "Generated suite not found")
        import io
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in self.list_files(run_id):
                path = self._safe_run_file(run_id, file["path"])
                archive.write(path, arcname=file["path"])
        return buffer.getvalue()

    def start_replay(
        self,
        run_id: str,
        request: ReplayRequest,
    ) -> RunRecord:
        run = self._load_run(run_id)
        if run.status != "COMPLETE":
            raise WorkbenchError(409, "Only completed discovery runs can be replayed")
        if run.replay_task is not None and not run.replay_task.done():
            raise WorkbenchError(409, "A replay is already running")
        if request.execution_mode == "container" and request.visible_browser:
            raise WorkbenchError(
                400,
                "Containerized replay only supports headless execution",
            )
        if request.execution_mode == "local" and request.visible_browser:
            if not request.developer_confirmed:
                raise WorkbenchError(
                    403,
                    "Opt-in local headed host Chrome replay requires explicit developer confirmation",
                )
        if request.execution_mode == "container":
            docker_ok, docker_detail = self.container_runner.is_docker_available()
            if not docker_ok:
                raise WorkbenchError(
                    503,
                    f"Containerized replay failed closed because Docker is unavailable: {docker_detail}",
                )
        self._validate_secrets(request.secrets)
        unauthorized = set(request.secrets) - set(run.required_secret_keys)
        if unauthorized:
            raise WorkbenchError(400, "Replay secret override key is not required by this run")
        run.replay_status = "QUEUED"
        run.replay_output.clear()
        run.replay_duration_seconds = None
        run.replay_secret_values = dict(request.secrets)
        self._emit(run, "replay_status", {
            "status": "QUEUED",
            "message": f"Zero-token replay queued ({request.execution_mode})",
        })
        run.replay_start_event_id = run.event_sequence
        self._persist_metadata(run)
        run.replay_task = asyncio.create_task(
            self._run_replay(run, request)
        )
        return run

    async def _run_replay(
        self,
        run: RunRecord,
        request: ReplayRequest,
    ) -> None:
        async with self._lock:
            run.replay_status = "RUNNING"
            started = time.monotonic()
            self._emit(run, "replay_status", {
                "status": "RUNNING",
                "message": "Running standalone pytest suite (0 LLM tokens)",
            })
            secrets = {**run.secret_values, **run.replay_secret_values}
            missing = set(run.required_secret_keys) - set(secrets)
            if missing:
                run.replay_status = "NEED_SECRETS"
                self._emit(run, "replay_complete", {
                    "status": "NEED_SECRETS",
                    "missing_secret_keys": sorted(missing),
                })
                self._persist_metadata(run)
                run.replay_secret_values.clear()
                return

            target = self._run_directory(run.run_id)
            egress_policy = build_egress_rules(run.allowed_domains)
            if request.execution_mode == "container":
                try:
                    command = self.container_runner.build_container_command(
                        suite_dir=target,
                        egress_policy=egress_policy,
                        secret_env=secrets,
                        visible_browser=request.visible_browser,
                    )
                except ContainerIsolationError as exc:
                    run.replay_status = "FAIL"
                    safe_error = str(self._redact_data(run, str(exc)))[:500]
                    run.replay_output.append(safe_error)
                    self._emit(run, "replay_output", {"stream": "stderr", "line": safe_error})
                    self._emit(run, "replay_complete", {
                        "status": "FAIL",
                        "duration_seconds": 0.0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                    })
                    self._persist_metadata(run)
                    run.replay_secret_values.clear()
                    return
                env = {"PATH": os.environ.get("PATH", "")}
            else:
                env = os.environ.copy()
                env.pop("OPENAI_API_KEY", None)
                env.pop("DOCKER_HOST", None)
                for key in run.required_secret_keys:
                    env.pop(key, None)
                env.update(secrets)
                env["AI_QA_HEADLESS"] = "0" if request.visible_browser else "1"
                env["AI_QA_DEMO_HOLD_SECONDS"] = (
                    "2" if request.visible_browser else "0"
                )
                env["AI_QA_ALLOWED_DOMAINS"] = ",".join(egress_policy.allowed_domains)
                env["AI_QA_HOST_RESOLVER_RULES"] = egress_policy.host_resolver_rules
                env["AI_QA_PROXY_PAC_URL"] = egress_policy.proxy_pac_url
                command = [sys.executable, "-m", "pytest", "-v", str(target)]
            process = None
            readers: list[asyncio.Task[None]] = []
            try:
                process_options: dict[str, Any] = {}
                if os.name == "nt":
                    process_options["creationflags"] = (
                        subprocess.CREATE_NEW_PROCESS_GROUP
                    )
                process = await self._subprocess_factory(
                    *command,
                    cwd=str(self.project_root),
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **process_options,
                )

                async def pump(stream: Any, source: str) -> None:
                    while True:
                        chunk = await stream.readline()
                        if not chunk:
                            return
                        line = chunk.decode("utf-8", errors="replace").rstrip()
                        line = str(self._redact_data(run, line))
                        run.replay_output.append(line)
                        if len(run.replay_output) > 1000:
                            del run.replay_output[:-1000]
                        self._emit(run, "replay_output", {
                            "stream": source,
                            "line": line[:4000],
                        })

                readers = [
                    asyncio.create_task(pump(process.stdout, "stdout")),
                    asyncio.create_task(pump(process.stderr, "stderr")),
                ]
                try:
                    await asyncio.wait_for(
                        process.wait(),
                        timeout=REPLAY_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    await self._terminate_process_tree(process)
                    await process.wait()
                    run.replay_status = "TIMEOUT"
                    self._emit(run, "replay_output", {
                        "stream": "stderr",
                        "line": (
                            "Replay timed out after "
                            f"{REPLAY_TIMEOUT_SECONDS} seconds"
                        ),
                    })
                await asyncio.gather(*readers)
                if run.replay_status != "TIMEOUT":
                    run.replay_status = (
                        "PASS" if process.returncode == 0 else "FAIL"
                    )
            except Exception as exc:
                run.replay_status = "FAIL"
                safe_error = str(self._redact_data(run, str(exc)))[:500]
                run.replay_output.append(safe_error)
                self._emit(run, "replay_output", {
                    "stream": "stderr",
                    "line": safe_error,
                })
            finally:
                if process is not None and process.returncode is None:
                    await self._terminate_process_tree(process)
                    await process.wait()
                if readers:
                    await asyncio.gather(*readers, return_exceptions=True)
                run.replay_duration_seconds = round(time.monotonic() - started, 3)
                self._emit(run, "replay_complete", {
                    "status": run.replay_status,
                    "duration_seconds": run.replay_duration_seconds,
                    "input_tokens": 0,
                    "output_tokens": 0,
                })
                self._persist_metadata(run)
                run.replay_secret_values.clear()

    @staticmethod
    async def _terminate_process_tree(process: Any) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt" and getattr(process, "pid", None) is not None:
            killer = None
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=10)
                if killer.returncode == 0:
                    return
            except (OSError, asyncio.TimeoutError):
                if killer is not None and killer.returncode is None:
                    killer.kill()
                    await killer.wait()
        try:
            process.kill()
        except ProcessLookupError:
            return

    async def stream_replay_events(
        self,
        run_id: str,
        after: int = 0,
    ) -> AsyncIterator[str]:
        run = self._load_run(run_id)
        if run.replay_status is None:
            raise WorkbenchError(409, "No replay has been started")
        cursor = max(0, after, run.replay_start_event_id - 1)
        if not run.events and run.replay_status not in {"QUEUED", "RUNNING"}:
            yield (
                "event: replay_complete\n"
                f"data: {json.dumps({'status': run.replay_status, 'duration_seconds': run.replay_duration_seconds, 'input_tokens': 0, 'output_tokens': 0})}\n\n"
            )
            return
        while True:
            pending = [
                event for event in run.events
                if event["id"] > cursor and event["event"].startswith("replay_")
            ]
            for event in pending:
                cursor = event["id"]
                yield (
                    f"id: {event['id']}\n"
                    f"event: {event['event']}\n"
                    f"data: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                )
            task = run.replay_task
            if task is None or task.done():
                if run.replay_status != "RUNNING":
                    break
            if not pending:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.25)
