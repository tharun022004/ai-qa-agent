# Implementation Report: AI QA Agent, Phases 1–5

**Prepared:** 2026-12-12  
**Project:** Low-Token AI Automation Script Generator  
**Specification:** [Technical Design Document](./ai_qa_agent_tdd.md) (v3.1)  
**Repository guidance:** [Copilot instructions](../.github/copilot-instructions.md)  
**Status:** Gate 1 implementation through Phase 5 is present in the working tree. The complete current test suite passes. This report does not claim production readiness or completion of Gate 2 hardening.

## 1. Executive summary

The project now implements the five requested Gate 1 phases: typed workflow/LLM contracts, DOM and locator intelligence, a Selenium MCP adapter, deterministic governance and orchestration, and a typed IR compiler with CLI and end-to-end tests.

The central safety boundary is maintained: the LLM proposes actions and outcomes, while deterministic Python code validates the response, checks the snapshot and locator, applies trusted policy, executes browser actions, verifies outcomes, and authorizes completion. The LLM receives compact element rows bound to a snapshot identifier rather than raw HTML or XPath strings. Secrets are referenced by environment-variable name and resolved locally.

The latest full-suite run completed with **93 passed**, including both E2E tests and the live MCP integration test. A focused serialization test also verifies that compiling a log and its JSON round-trip produce identical IR and preserve the original `start_url`.

## 2. Scope and implementation status

| Phase | Scope delivered | Status |
|---|---|---|
| 1 | Repository structure, trusted configuration, Pydantic v2 workflow/LLM/action-log/IR models, contract tests | Complete |
| 2 | Browser-executed DOM distiller, locator rules and validation, versioned snapshots, XPath-masked prompt formatting | Complete |
| 3 | Official Python MCP stdio client, live tool/schema discovery, browser adapter methods, mocked unit tests and live integration test | Complete |
| 4 | Deterministic policy, secret resolution/redaction, verification, safe retries, completion gate, action logging, LLM client and orchestration | Complete |
| 5 | Verified-log-to-IR builder, Jinja2 compiler, validation pipeline, CLI, local portal, compiler and full-workflow E2E suites | Complete |

This scope does not include production hardening such as containerized execution, cross-browser testing, distributed browser workers, or a production test-data lifecycle service.

## 3. Architecture and end-to-end flow

1. `WorkflowInput` is validated. The trusted hostname allowlist, pinned MCP command and timeouts come from [settings.py](../config/settings.py), not from workflow JSON.
2. The orchestrator starts an isolated Selenium MCP browser session and navigates to the allowed starting URL.
3. [dom_distiller.js](../src/browser/dom_distiller.js) examines interactive elements and creates local locator metadata. The locator engine applies the priority rules from [locator_rules.json](../config/locator_rules.json), checks uniqueness and semantics, and supports pre-action revalidation.
4. The snapshot manager assigns a versioned ID such as `page_001`, stores the XPath-bearing locator metadata locally, and emits only compact `ID|tag|label` rows for the LLM.
5. The LLM returns a strict Pydantic-validated response. Only `CONTINUE`, `PROPOSE_DONE`, `FAIL`, and `NEED_HUMAN` are accepted; `DONE`, `COMPLETE`, unknown commands, extra authority fields, stale snapshots, and raw secret templates are rejected.
6. The policy layer checks domain and action scope, classifies risk locally, resolves `value_ref` values from environment variables, and redacts secret values from applicable logs and diagnostics.
7. The orchestrator revalidates the locator immediately before each browser interaction. Selenium execution is followed by execution and outcome verification. Retry decisions depend on the deterministic risk class and dispatch outcome.
8. The completion gate alone can authorize `COMPLETE`, and only when required steps and assertions pass without unresolved errors.
9. The action logger writes a validated `WorkflowExecutionLog` with action/assertion records, token telemetry, and the original workflow `start_url`. The IR builder rejects incomplete or unsuccessful logs and creates a typed `TestWorkflowIR`.
10. The compiler renders standalone Selenium/pytest files from the IR with Jinja2 and no LLM call. The validator checks IR, Python syntax, imports, and test collection. The E2E tests additionally execute generated suites against the local portal.

### Trust and data boundaries

- **LLM input:** snapshot ID, compact element rows, workflow goal and pruned execution summaries. No raw HTML or XPath locator strings.
- **LLM authority:** proposal only. The model cannot mark a workflow complete or assign trusted risk/idempotency flags.
- **Trusted config:** allowed domains, MCP command and timeout defaults are loaded from application configuration.
- **Secrets:** workflow actions use `value_ref` names. Values are read locally from `os.environ`; generated source uses `os.getenv(...)` rather than embedding those values.
- **Generated code:** produced deterministically from the validated IR and checked for syntax and imports before collection/execution.

## 4. Phase-by-phase implementation detail

### Phase 1 — scaffold and typed contracts

Created the requested package and test layout, including `config/`, `templates/`, `examples/`, `logs/`, `output/`, `src/` subpackages, and `tests/unit/`, `tests/integration/`, `tests/e2e/`, and `tests/fixtures/`. Python packages have their `__init__.py` files. [pytest.ini](../pytest.ini) sets `pythonpath = .`, `testpaths = tests`, the asyncio fixture loop scope, and test markers. Explicit test paths can still select generated suites beneath `output/`.

Trusted configuration includes the hostname allowlist, the pinned `npx -y @angiejones/mcp-selenium@0.2.3` command, timeout defaults, and an eight-tier locator priority list with dynamic-ID patterns and categorical stability labels.

The Pydantic models cover workflow input, strict LLM responses and typed commands/assertions, action and assertion logs, token telemetry, and the typed test workflow IR. Input/LLM contracts forbid extra fields; workflow input cannot supply allowed domains. Secret-template forms and unauthorized completion statuses are rejected. LLM `value_ref` fields expose the existing uppercase environment-variable-name pattern in generated JSON Schema as well as enforcing it at runtime.

**Milestone test result:** 19 tests passed.

### Phase 2 — browser intelligence

[dom_distiller.js](../src/browser/dom_distiller.js) is a self-contained browser script for identifying visible, enabled, interactable semantic/ARIA/contenteditable elements. It gathers labels and context, builds candidate relative XPaths according to configured priority, checks locator uniqueness, avoids configured dynamic-ID patterns, and tracks significant DOM changes with a mutation observer.

[locator_engine.py](../src/browser/locator_engine.py) loads the trusted locator rules and performs uniqueness, duplicate, dynamic-ID, semantic/context, and pre-action validity checks. [snapshot_manager.py](../src/browser/snapshot_manager.py) maintains snapshot IDs and local mappings, invalidates stale snapshots, and formats the compact LLM payload without XPath or raw HTML.

**Milestone test result:** JavaScript syntax check passed; 44 tests passed.

### Phase 3 — Selenium MCP integration

Before implementing the adapter, the pinned MCP server was connected over stdio and its live tools/resources were inspected. Discovered tools:

`start_browser`, `navigate`, `interact`, `send_keys`, `get_element_text`, `press_key`, `upload_file`, `take_screenshot`, `close_session`, `get_element_attribute`, `execute_script`, `window`, `frame`, `alert`, `add_cookie`, `get_cookies`, `delete_cookie`, and `diagnostics`.

Discovered resources: `browser-status://current` and `accessibility://current`. The live tool listing returned null `inputSchema` values, so the pinned package’s installed source was used to corroborate concrete argument schemas; tool names and call parameters were not guessed. The adapter also obtains the current URL using a verified `execute_script` call returning `window.location.href`.

[mcp_client.py](../src/browser/mcp_client.py) uses the official Python MCP stdio client, discovers and caches tools, validates outgoing arguments, isolates session lifecycle, exposes browser operations through an injectable adapter, and maps transport/Selenium failures to typed errors. Unit tests use mocked MCP sessions; the integration test uses the real pinned server.

**Milestone test result:** 54 non-integration tests and one live integration test passed.

### Phase 4 — governance and orchestration

- [policy_engine.py](../src/execution/policy_engine.py) enforces the trusted domain allowlist, locally classifies risk (`read_only`, `reversible_ui`, `state_changing`, `destructive`), resolves environment-backed references, redacts resolved values, and constrains proposed actions.
- [verifier.py](../src/execution/verifier.py) checks interaction success and evaluates supported outcome assertions using condition-based polling.
- [retry_manager.py](../src/execution/retry_manager.py) distinguishes dispatch/outcome states and blocks automatic retries for state-changing, destructive, and unknown-outcome actions. Safe retries are bounded.
- [completion_gate.py](../src/execution/completion_gate.py) is the sole completion authority.
- [action_logger.py](../src/execution/action_logger.py) writes validated structured logs, assertions, retry/error information, and token telemetry with redaction.
- [llm_client.py](../src/orchestration/llm_client.py) defines an injectable `LLMClient` protocol and an OpenAI-compatible client implemented with `urllib.request`; it sends the compact `LLMResponse` JSON Schema, requests JSON-object mode, sets explicit JSON and User-Agent headers, validates returned JSON as `LLMResponse`, redacts validation diagnostics, and records token usage.
- [orchestrator.py](../src/orchestration/orchestrator.py) coordinates the injected browser, snapshot, locator, policy, verification, retry, completion, logging, and LLM components. It checks allowed navigation, refreshes after relevant DOM changes, revalidates locators before actions, supplies only workflow-authorized `value_ref` names to the LLM, prunes prior element blocks from history, and closes browser resources in teardown. The policy layer rejects references outside the workflow’s allowed list.

**Milestone test result:** 81 tests passed, with the live integration test deselected at that checkpoint.

### Phase 5 — typed compiler, CLI and E2E

[ir_builder.py](../src/compiler/ir_builder.py) accepts only `COMPLETE` logs with successful, verified actions and passing assertions. It rejects missing required assertions/locators and invalid secret-reference names. It maps logged selectors into typed locator definitions, groups page/component references, preserves assertion operators and uses environment-variable names rather than resolved secret values. The original start URL is stored in the execution log and is the same source for both `run` and `compile`; older logs without it fall back to their first verified step URL.

[compiler.py](../src/compiler/compiler.py) renders `page_object.j2`, `component.j2`, and `test_script.j2` deterministically. Generated tests use explicit Selenium waits, cover the supported assertion operators, use environment lookups for secret references, default to headless Chrome, and always quit the WebDriver. The output structure is:

```text
<output>/
├── pages/
│   ├── __init__.py
│   └── <page_object>.py
├── components/
│   ├── __init__.py
│   └── <component>.py
├── tests/
│   └── test_<workflow>.py
├── conftest.py
└── workflow_ir.json
```

[validator.py](../src/compiler/validator.py) enforces four automated stages: Pydantic IR validation, `ast.parse()` syntax validation, AST import/dynamic-execution checks, and subprocess `pytest --collect-only`.

[main.py](../main.py) provides:

- `run`: validate a workflow JSON, execute it through the orchestrator, save `action_log.json`, then build, compile, and validate the generated suite.
- `compile`: compile an existing verified action log with zero LLM calls.

[mock_portal_server.py](../tests/fixtures/mock_portal_server.py) uses only Python’s standard library (`http.server` and threading). It simulates a login form, validation, an orders dashboard, status filtering, and dynamic DOM updates. The sample input is [pending_orders_workflow.json](../examples/pending_orders_workflow.json).

Two independent E2E tests cover compiler-only execution and the full real-browser workflow. The full workflow uses a deterministic scripted LLM and local test credentials, verifies completion and saved telemetry, compiles the log, validates the suite, checks generated files for secret leakage, and runs the generated pytest suite without an LLM.

## 5. Repository implementation inventory

### Configuration and CLI

- [config/settings.py](../config/settings.py)
- [config/locator_rules.json](../config/locator_rules.json)
- [main.py](../main.py)
- [pytest.ini](../pytest.ini)
- [examples/pending_orders_workflow.json](../examples/pending_orders_workflow.json)

### Source modules

- **Models:** [workflow.py](../src/models/workflow.py), [llm_contract.py](../src/models/llm_contract.py), [action_log.py](../src/models/action_log.py), [ir.py](../src/models/ir.py)
- **Browser:** [dom_distiller.js](../src/browser/dom_distiller.js), [locator_engine.py](../src/browser/locator_engine.py), [snapshot_manager.py](../src/browser/snapshot_manager.py), [mcp_client.py](../src/browser/mcp_client.py)
- **Execution:** [policy_engine.py](../src/execution/policy_engine.py), [verifier.py](../src/execution/verifier.py), [retry_manager.py](../src/execution/retry_manager.py), [completion_gate.py](../src/execution/completion_gate.py), [action_logger.py](../src/execution/action_logger.py)
- **Orchestration:** [llm_client.py](../src/orchestration/llm_client.py), [orchestrator.py](../src/orchestration/orchestrator.py)
- **Compiler:** [ir_builder.py](../src/compiler/ir_builder.py), [compiler.py](../src/compiler/compiler.py), [validator.py](../src/compiler/validator.py)
- **Templates:** [page_object.j2](../templates/page_object.j2), [component.j2](../templates/component.j2), [test_script.j2](../templates/test_script.j2)

### Tests and fixtures

- Unit tests: [test_models.py](../tests/unit/test_models.py), [test_browser_intelligence.py](../tests/unit/test_browser_intelligence.py), [test_mcp_client.py](../tests/unit/test_mcp_client.py), [test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py), [test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py)
- Live MCP integration: [test_mcp_live.py](../tests/integration/test_mcp_live.py)
- E2E: [test_compiler_e2e.py](../tests/e2e/test_compiler_e2e.py), [test_full_workflow_e2e.py](../tests/e2e/test_full_workflow_e2e.py)
- Fixture: [mock_portal_server.py](../tests/fixtures/mock_portal_server.py)

## 6. Dependency and environment record

The existing [requirements.txt](../requirements.txt) was not changed. Its pinned dependencies are:

```text
pydantic==2.14.4
selenium==4.55.0
mcp==2.3.0
Jinja2==3.1.6
pytest==9.2.0
pytest-html==4.2.0
pytest-asyncio==1.5.0
```

The MCP server is pinned separately in trusted configuration to `@angiejones/mcp-selenium@0.2.3`. No Flask or other unpinned dependency was introduced. Tests were run in the repository virtual environment on Windows with Python 3.12.5.

## 7. Verification record

Latest verification commands and results:

| Command | Result |
|---|---:|
| `.venv\Scripts\python.exe -m pytest -v tests\unit\test_compiler_and_validator.py` | 5 passed |
| `.venv\Scripts\python.exe -m pytest -v` | 93 passed |
| `.venv\Scripts\python.exe -m pytest -v --collect-only output\live_demo` | 1 generated test collected |

The generated suite was also explicitly executed by path; it selected the generated test but failed at runtime because `QA_PORTAL_USERNAME` was not set in the environment. This is separate from pytest path selection. The unqualified global `python` executable on this machine does not have pytest installed, so the project virtual-environment interpreter was used for the successful full run.

The full suite includes the live MCP integration test. Both E2E tests passed. The full-workflow E2E asserted:

| Telemetry field | Value |
|---|---:|
| `input_tokens` | 100 |
| `output_tokens` | 32 |
| `llm_calls` | 4 |
| `retry_tokens` | 0 |

It also confirmed `COMPLETE` status, passing assertions, a redacted saved action log, no hardcoded test password in generated Python, and successful standalone generated-suite execution.

The non-integration suite includes the JavaScript syntax check for the DOM distiller. The separate phase-2 `node --check src/browser/dom_distiller.js` check also passed.

## 8. Deviations, limitations, and follow-up

### Deliberate Phase 5 interface additions

The existing IR needed enough deterministic data to generate an independently executable test. Accordingly, `TestWorkflowIR` now has a start URL and typed locator declarations, and logged assertions retain locator/page/attribute metadata. The action log retains safe action values and `value_ref` names where required for compilation. These changes do not put resolved secrets into the IR or generated source.

The full-workflow E2E also required browser, locator engine, and snapshot manager instances to share state. The orchestrator/MCP wiring was adjusted accordingly, and live script return plumbing and option-label-to-option-value selection were corrected to match actual browser behavior.

### TDD items not fully automated or separately represented

- The TDD describes a seven-stage compiler/validation pipeline. The implemented `Validator` provides the four automated stages explicitly requested for Phase 5: IR validation, Python syntax, import/dynamic execution checks, and test collection. Standalone runtime execution and business outcomes are covered by the E2E tests rather than `Validator`; repeatability/PR review is not an automated validator stage.
- The TDD names separate `history_manager.py` and `state_detector.py` modules. History pruning and mutation-driven refresh are implemented in the orchestration/snapshot flow, but those standalone modules are not present.
- The checked-in test portal is a stdlib HTTP server, not Flask, as required by the no-new-dependency constraint.
- Generated-code checks are static AST/import checks plus test collection; they are not a container or OS-level sandbox.
- Screenshot secret-redaction behavior, cross-browser behavior, repeated-run confidence metrics, and the TDD’s Gate 1 aggregate target of ten scenarios with at least 90% workflow success have not been established by the current test set.
- `pytest-html` remains pinned but automated HTML report generation is not wired into the CLI.
- No production-readiness claim is made. The TDD’s Gate 2 hardening—including sandboxed execution, expanded browser contexts, concurrency, and broader evaluation—remains future work.

At the time this report was prepared, implementation changes were present in the working tree and had not been committed.

## 9. Team handoff

Recommended review sequence:

1. Read the [TDD](./ai_qa_agent_tdd.md) and this report together, paying particular attention to the validation-pipeline and Gate 2 notes above.
2. Review trusted configuration and contract boundaries first, then browser/MCP execution, governance/orchestration, and compiler output.
3. Re-run the complete test suite in the team’s intended environment. The live integration and E2E tests require the pinned npm MCP server and a working headless Chrome setup.
4. Before production use, prioritize sandboxing generated tests, verifying screenshot redaction, broadening repeatability/security evaluations, and deciding whether the TDD’s separate history/state modules and HTML reporting are required.
