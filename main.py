from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from pathlib import Path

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
from src.models.action_log import WorkflowExecutionLog
from src.models.workflow import WorkflowInput
from src.orchestration.llm_client import OpenAICompatibleLLMClient
from src.orchestration.orchestrator import Orchestrator


def _compile_log(
    log_path: Path,
    output_dir: Path,
) -> None:
    execution_log = WorkflowExecutionLog.model_validate_json(
        log_path.read_text(encoding="utf-8")
    )
    ir = IRBuilder().build(execution_log)
    Compiler().render(ir, output_dir)
    report = Validator().validate(ir, output_dir)
    print(f"Compiled and validated suite in {output_dir}")
    print(report.collection_output.strip())


def _parse_fallback_models(value: str | None) -> list[str] | None:
    if not value:
        return None
    models = list(dict.fromkeys(
        model.strip()
        for model in value.split(",")
        if model.strip()
    ))
    return models or None


async def _run_workflow(args: argparse.Namespace) -> int:
    workflow_path = Path(args.workflow)
    workflow = WorkflowInput.model_validate_json(
        workflow_path.read_text(encoding="utf-8")
    )
    execution_id = str(uuid.uuid4())
    settings_output = Path(args.output)
    log_path = Path(args.action_log)

    policy = PolicyEngine()
    snapshots = SnapshotManager()
    locators = LocatorEngine()
    browser = SeleniumMCPClient(
        execution_id=execution_id,
        locator_engine=locators,
        snapshot_manager=snapshots,
    )
    verifier = Verifier(browser)
    logger = ActionLogger(
        execution_id=execution_id,
        test_name=workflow.test_name,
        output_path=log_path,
        workflow_id=workflow.test_name,
        redactor=policy.redactor,
    )
    llm_client = OpenAICompatibleLLMClient(
        base_url=args.llm_base_url,
        model=args.llm_model,
        api_key=args.llm_api_key or os.getenv("OPENAI_API_KEY", "ollama"),
        redactor=policy.redactor,
        fallback_models=_parse_fallback_models(args.llm_fallback_models),
    )
    orchestrator = Orchestrator(
        browser=browser,
        snapshot_manager=snapshots,
        locator_engine=locators,
        policy_engine=policy,
        verifier=verifier,
        retry_manager=RetryManager(),
        completion_gate=CompletionGate(),
        action_logger=logger,
        llm_client=llm_client,
    )

    log = await orchestrator.run(workflow)
    print(f"Workflow status: {log.status}")
    if log.status != "COMPLETE":
        return 1
    ir = IRBuilder().build(log)
    Compiler().render(ir, settings_output)
    report = Validator().validate(ir, settings_output)
    print(f"Compiled and validated suite in {settings_output}")
    print(report.collection_output.strip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Low-token AI QA automation generator")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run a workflow and compile its verified log")
    run_parser.add_argument("workflow", help="WorkflowInput JSON file")
    run_parser.add_argument("--output", default="output", help="Generated suite directory")
    run_parser.add_argument("--action-log", default="logs/action_log.json")
    run_parser.add_argument("--llm-base-url", default="http://localhost:11434/v1")
    run_parser.add_argument("--llm-model", default="llama3")
    run_parser.add_argument("--llm-api-key", default=None)
    run_parser.add_argument(
        "--llm-fallback-models",
        default=None,
        help="Comma-separated fallback model names",
    )
    run_parser.set_defaults(handler=lambda args: asyncio.run(_run_workflow(args)))

    compile_parser = subparsers.add_parser(
        "compile",
        help="Compile a verified action_log.json with zero LLM calls",
    )
    compile_parser.add_argument("action_log", help="Verified WorkflowExecutionLog JSON")
    compile_parser.add_argument("--output", default="output", help="Generated suite directory")
    compile_parser.set_defaults(
        handler=lambda args: _compile_log(Path(args.action_log), Path(args.output))
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Serve the local browser inspection and script workbench",
    )
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8080)
    serve_parser.set_defaults(handler=_serve)

    index_parser = subparsers.add_parser(
        "index",
        help="Incrementally index a Java Selenium repository into SQLite FTS5",
    )
    index_parser.add_argument("repo_root", help="Path to target Java repository")
    index_parser.add_argument(
        "--db",
        default="logs/repo_index.sqlite",
        help="Path to SQLite index file",
    )
    index_parser.add_argument(
        "--query",
        default=None,
        help="Optional retrieval query to run after indexing",
    )
    index_parser.add_argument("--top-k", type=int, default=5)
    index_parser.add_argument(
        "--seed-registry",
        default=None,
        help="Optional Flow Registry JSON path to auto-seed drafts and check source drift",
    )
    index_parser.set_defaults(handler=_index_repo)
    return parser


def _index_repo(args: argparse.Namespace) -> int:
    from src.indexing.flow_registry import FlowRegistryManager
    from src.indexing.repo_indexer import RepoIndexer
    from src.indexing.repo_retriever import RepoRetriever

    stats = RepoIndexer(args.repo_root, args.db).index()
    print(
        f"Indexed {stats.total_files_scanned} Java files into {stats.db_path} "
        f"(added={stats.files_added}, updated={stats.files_updated}, "
        f"renamed={stats.files_renamed}, deleted={stats.files_deleted}, "
        f"unchanged={stats.files_unchanged}, errors={stats.files_errored})"
    )
    if args.seed_registry:
        report = FlowRegistryManager.seed_from_index(args.db, args.seed_registry)
        print(
            f"Seeded flow registry {report.registry_path} "
            f"(added={report.drafts_added}, refreshed={report.drafts_refreshed}, "
            f"verified_preserved={report.verified_preserved}, stale={report.verified_marked_stale})"
        )
    if args.query:
        hits = RepoRetriever(args.db).search_methods(args.query, top_k=args.top_k)
        summary = RepoRetriever.format_prompt_candidates(hits)
        print(summary or "No matching methods found.")
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("src.web.app:app", host=args.host, port=args.port)
    return 0


def main() -> int:
    args = build_parser().parse_args()
    result = args.handler(args)
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
