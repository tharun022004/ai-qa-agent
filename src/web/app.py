from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from src.web.schemas import (
    ApprovalDecisionRequest,
    ReplayAccepted,
    ReplayRequest,
    RunAccepted,
    RunCreateRequest,
)
from src.web.service import PROJECT_ROOT, WorkbenchError, WorkbenchService


STATIC_ROOT = Path(__file__).with_name("static")
app = FastAPI(title="AI QA Agent Workbench", version="1.0")
service = WorkbenchService()
app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")


@app.exception_handler(WorkbenchError)
async def handle_workbench_error(
    request: Request,
    exc: WorkbenchError,
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": str(exc)},
    )


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    # FastAPI's default validation response includes submitted input values.
    return JSONResponse(
        status_code=422,
        content={"detail": "Invalid request payload"},
    )


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_ROOT / "index.html")


@app.get("/api/presets")
async def presets() -> list[dict[str, Any]]:
    examples = PROJECT_ROOT / "examples"
    result: list[dict[str, Any]] = []
    for path in sorted(examples.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("start_url"), str)
                or not isinstance(data.get("steps"), list)
            ):
                continue
            result.append({
                "id": path.stem,
                "name": path.stem.replace("_", " "),
                "test_name": str(data.get("test_name", "")),
                "start_url": data["start_url"],
                "steps": data["steps"],
                "expected_assertions": data.get("expected_assertions", []),
                "required_secret_keys": data.get("value_refs", []),
            })
        except (OSError, json.JSONDecodeError):
            continue
    return result


@app.get("/api/runs")
async def list_runs() -> list[dict[str, Any]]:
    return service.list_runs()


@app.post("/api/runs", status_code=202, response_model=RunAccepted)
async def create_run(request: RunCreateRequest) -> RunAccepted:
    run = service.create_run(request)
    return RunAccepted(run_id=run.run_id, status=run.status)


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    return service.get_run(run_id)


@app.get("/api/runs/{run_id}/events")
async def run_events(
    run_id: str,
    after: int = Query(default=0, ge=0),
) -> StreamingResponse:
    return StreamingResponse(
        service.stream_events(run_id, after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/runs/{run_id}/xpaths")
async def run_xpaths(run_id: str) -> list[dict[str, Any]]:
    return service.xpaths(run_id)


@app.get("/api/runs/{run_id}/action-log")
async def action_log(run_id: str) -> dict[str, Any]:
    return service.read_action_log(run_id)


@app.get("/api/runs/{run_id}/files")
async def run_files(run_id: str) -> list[dict[str, Any]]:
    return service.list_files(run_id)


@app.get("/api/runs/{run_id}/files/{file_path:path}")
async def run_file(run_id: str, file_path: str) -> JSONResponse:
    return JSONResponse({"path": file_path, "content": service.read_file(run_id, file_path)})


@app.get("/api/runs/{run_id}/download")
async def download_suite(run_id: str) -> StreamingResponse:
    import io

    content = service.make_zip(run_id)
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{run_id}.zip"',
            "Content-Length": str(len(content)),
        },
    )


@app.get("/api/runs/{run_id}/approval")
async def get_pending_approval(run_id: str) -> dict[str, Any]:
    return service.get_pending_approval(run_id)


@app.post("/api/runs/{run_id}/approval")
async def submit_approval(
    run_id: str,
    request: ApprovalDecisionRequest,
) -> dict[str, Any]:
    return service.submit_approval(run_id, request)


@app.post(
    "/api/runs/{run_id}/replay",
    status_code=202,
    response_model=ReplayAccepted,
)
async def replay_run(run_id: str, request: ReplayRequest) -> ReplayAccepted:
    run = service.start_replay(run_id, request)
    return ReplayAccepted(run_id=run.run_id, replay_status=str(run.replay_status))


@app.get("/api/runs/{run_id}/replay/events")
async def replay_events(
    run_id: str,
    after: int = Query(default=0, ge=0),
) -> StreamingResponse:
    return StreamingResponse(
        service.stream_replay_events(run_id, after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
