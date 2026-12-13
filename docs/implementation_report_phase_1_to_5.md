# Implementation Report: AI QA Agent — Phases 1–5 and Reliability Hardening

**Prepared:** 2026-12-14
**Project:** Low-Token AI Automation Script Generator  
**Specification:** [Technical Design Document](./ai_qa_agent_tdd.md) (v3.1)  
**Repository guidance:** [Copilot instructions](../.github/copilot-instructions.md)  
**Status:** Phases 1–5, the local Web Inspection/Script Review/Live Demo Workbench, and the reliability work documented below are present in the working tree. The latest complete repository test run passes. This report does not claim production readiness or completion of Gate 2 hardening.

## 1. Executive summary

The project implements the five requested Gate 1 phases: typed workflow/LLM contracts, DOM and locator intelligence, a Selenium MCP adapter, deterministic governance and orchestration, and a typed IR compiler with CLI and end-to-end tests. It also includes a local FastAPI workbench for inspection, script review, and zero-token replay. Subsequent hardening has addressed live multi-page navigation, viewport and obstruction handling, repeated-card disambiguation, snapshot refresh safety, assertion defaults, generated Page Object routing, desktop viewport consistency, rate-limited LLM APIs, reliable search-form workflows, and transient browser UI failures.

The central safety boundary is maintained: the LLM proposes actions and outcomes, while deterministic Python code validates the response, checks the snapshot and locator, applies trusted policy, executes browser actions, verifies outcomes, and authorizes completion. The LLM receives compact element rows bound to a snapshot identifier rather than raw HTML or XPath strings. Secrets are referenced by environment-variable name and resolved locally.

The latest full-suite run completed with **187 passed**, including both E2E tests and the live MCP integration tests. Regression tests also cover fail-closed click-risk classification, dispatch-aware retry safety, prompt URL redaction, pre-click destination validation, assertion-slot accounting, completion-loop stagnation, multi-page prompt guidance, normalized select semantics, duplicate navigation-link scoping, input-button role/name handling, search-control retention, generated click retries, pre-dispatch action-target validation, failed-step error reporting, and fallback-model telemetry.

## 2. Scope and implementation status

| Phase | Scope delivered | Status |
|---|---|---|
| 1 | Repository structure, trusted configuration, Pydantic v2 workflow/LLM/action-log/IR models, contract tests | Complete |
| 2 | Browser-executed DOM distiller, locator rules and validation, versioned snapshots, XPath-masked prompt formatting | Complete |
| 3 | Official Python MCP stdio client, live tool/schema discovery, browser adapter methods, mocked unit tests and live integration test | Complete |
| 4 | Deterministic policy, secret resolution/redaction, verification, safe retries, completion gate, action logging, LLM client and orchestration | Complete |
| 5 | Verified-log-to-IR builder, Jinja2 compiler, validation pipeline, CLI, local portal, compiler and full-workflow E2E suites | Complete |
| Workbench extension | Local FastAPI inspection, script review, live progress, generated-file review/download, and zero-token replay UI/API | Complete |
| Follow-up hardening | Real-world navigation, compact snapshots, retry/fallback handling, locator ownership and desktop viewport consistency | Complete; details below |

This scope does not include production hardening such as containerized execution, cross-browser testing, distributed browser workers, or a production test-data lifecycle service.

## 3. Architecture and end-to-end flow

1. `WorkflowInput` is validated. The trusted hostname allowlist, pinned MCP command and timeouts come from [settings.py](../config/settings.py), not from workflow JSON.
2. The orchestrator starts an isolated Selenium MCP browser session, requests a 1440x900 desktop viewport, navigates to the allowed starting URL, and waits (bounded) for `document.readyState` before snapshotting.
3. [dom_distiller.js](../src/browser/dom_distiller.js) examines interactive elements and creates local locator metadata, including repeated-card `item_context` and separate landmark context. It distinguishes off-viewport click points from overlay obstruction while retaining strict overlay checks. The locator engine applies the priority rules from [locator_rules.json](../config/locator_rules.json), checks uniqueness and semantics, and supports pre-action scroll/revalidation.
4. The snapshot manager assigns a versioned ID such as `page_001`, stores XPath-bearing locator metadata locally, and emits at most 120 goal-prioritized `ID|tag|label` rows. It retains item/landmark context, counts omitted entries, and never renumbers the original element IDs.
5. The LLM returns a strict Pydantic-validated response. Only `CONTINUE`, `PROPOSE_DONE`, `FAIL`, and `NEED_HUMAN` are accepted; `DONE`, `COMPLETE`, unknown commands, extra authority fields, stale snapshots, and raw secret templates are rejected. The OpenAI-compatible client returns the model name that actually answered, including after configured fallback, and proposal progress events expose that name.
6. The policy layer checks domain and action scope, classifies risk locally, resolves `value_ref` values from environment variables, and redacts secret values from applicable logs and diagnostics.
7. The orchestrator revalidates the locator immediately before each browser interaction and checks that fill/select commands agree with target tag/type/role before dispatch. Invalid action-target proposals carry a sanitized reason into turn history and trigger replanning instead of browser dispatch or a premature run failure. Selenium execution is followed by execution and outcome verification. URL-changing actions wait for page readiness, validate the resulting domain, invalidate the source snapshot and distill the destination. Planned targets are re-resolved by unique XPath or semantic metadata; unresolved targets trigger replanning rather than falling back to stale integer IDs. Retry decisions depend on deterministic risk and dispatch outcome.
8. The completion gate alone can authorize `COMPLETE`, and only when required steps and assertions pass without unresolved errors.
9. The action logger writes a validated `WorkflowExecutionLog` with action/assertion records, token telemetry, the original workflow `start_url`, and redacted locator-validation reasons. Actions retain their source-page URL; assertions retain the URL at verification time. Unrecoverable pre-action validation errors are persisted and escalated to `NEED_HUMAN`, and unexpected run exceptions persist `FAIL` before propagating. The IR builder rejects incomplete or unsuccessful logs and creates a typed `TestWorkflowIR`.
10. The compiler renders standalone Selenium/pytest files from the IR with Jinja2 and no LLM call. The validator checks IR, Python syntax, imports, and test collection. The E2E tests additionally execute generated suites against the local portal.
11. The optional local workbench serves a static SPA and API for run inspection, page-wise verified locators, generated files, event streams, and standalone pytest replay. Discovery and replay browser sessions are serialized; replay secrets are supplied only in memory and the subprocess environment.

### Trust and data boundaries

- **LLM input:** snapshot ID, compact element rows, workflow goal and pruned execution summaries. No raw HTML or XPath locator strings.
- **LLM authority:** proposal only. The model cannot mark a workflow complete or assign trusted risk/idempotency flags.
- **Trusted config:** allowed domains, MCP command and timeout defaults are loaded from application configuration.
- **Secrets:** workflow actions use `value_ref` names. Values are read locally from `os.environ`; generated source uses `os.getenv(...)` rather than embedding those values.
- **Generated code:** produced deterministically from the validated IR and checked for syntax and imports before collection/execution.
- **Workbench:** API responses and saved metadata expose secret key names only. Secret values and the LLM API key remain in per-run memory and are injected only into the discovery/replay process environments. File reads resolve paths and enforce containment within the selected run directory.

## 4. Phase-by-phase implementation detail

### Phase 1 — scaffold and typed contracts

Created the requested package and test layout, including `config/`, `templates/`, `examples/`, `logs/`, `output/`, `src/` subpackages, and `tests/unit/`, `tests/integration/`, `tests/e2e/`, and `tests/fixtures/`. Python packages have their `__init__.py` files. [pytest.ini](../pytest.ini) sets `pythonpath = .`, `testpaths = tests`, the asyncio fixture loop scope, and test markers. Explicit test paths can still select generated suites beneath `output/`.

Trusted configuration includes the hostname allowlist, the pinned `npx -y @angiejones/mcp-selenium@0.2.3` command, timeout defaults, and an eight-tier locator priority list with dynamic-ID patterns and categorical stability labels.

The Pydantic models cover workflow input, strict LLM responses and typed commands/assertions, action and assertion logs, token telemetry, and the typed test workflow IR. Input/LLM contracts forbid extra fields; workflow input cannot supply allowed domains. Secret-template forms and unauthorized completion statuses are rejected. LLM `value_ref` fields expose the existing uppercase environment-variable-name pattern in generated JSON Schema as well as enforcing it at runtime.

**Milestone test result:** 19 tests passed.

### Phase 2 — browser intelligence

[dom_distiller.js](../src/browser/dom_distiller.js) is a self-contained browser script for identifying visible, enabled, interactable semantic/ARIA/contenteditable elements. It gathers labels, repeated-item context and a separate landmark field, builds candidate relative XPaths according to configured priority, checks locator uniqueness, avoids configured dynamic-ID patterns, and tracks significant DOM changes with a mutation observer. Off-viewport click points are not misclassified as overlays; genuine overlay detection remains active.

[locator_engine.py](../src/browser/locator_engine.py) loads the trusted locator rules and performs uniqueness, duplicate, dynamic-ID, semantic/context, and pre-action validity checks. Before interaction, the orchestrator scrolls off-screen targets into view, recomputes the click point, and records a descriptive obstruction reason if another element covers it. [snapshot_manager.py](../src/browser/snapshot_manager.py) maintains snapshot IDs and local mappings, invalidates stale snapshots, disambiguates repeated controls with `item_context`, and formats a bounded compact LLM payload without XPath or raw HTML.

**Milestone test result:** JavaScript syntax check passed; 44 tests passed at the Phase 2 checkpoint. Follow-up browser-intelligence tests cover repeated controls, visible-text labeling, landmark retention, payload bounds, omission accounting, and XPath/HTML leak rejection.

### Phase 3 — Selenium MCP integration

Before implementing the adapter, the pinned MCP server was connected over stdio and its live tools/resources were inspected. Discovered tools:

`start_browser`, `navigate`, `interact`, `send_keys`, `get_element_text`, `press_key`, `upload_file`, `take_screenshot`, `close_session`, `get_element_attribute`, `execute_script`, `window`, `frame`, `alert`, `add_cookie`, `get_cookies`, `delete_cookie`, and `diagnostics`.

Discovered resources: `browser-status://current` and `accessibility://current`. The live tool listing returned null `inputSchema` values, so the pinned package’s installed source was used to corroborate concrete argument schemas; tool names and call parameters were not guessed. The adapter also obtains the current URL using a verified `execute_script` call returning `window.location.href`.

[mcp_client.py](../src/browser/mcp_client.py) uses the official Python MCP stdio client, discovers and caches tools, validates outgoing arguments, isolates session lifecycle, exposes browser operations through an injectable adapter, and maps transport/Selenium failures to typed errors. Live MCP Chrome sessions request a 1440x900 window so navigation discovery uses a desktop layout. The generated standalone Selenium fixture uses the same dimensions through Chrome options and an explicit window-size fallback. Unit tests use mocked MCP sessions; the integration test uses the real pinned server.

**Milestone test result:** 54 non-integration tests and one live integration test passed.

### Phase 4 — governance and orchestration

- [policy_engine.py](../src/execution/policy_engine.py) enforces the trusted domain allowlist, locally classifies risk (`read_only`, `reversible_ui`, `state_changing`, `destructive`), resolves environment-backed references, redacts resolved values, and constrains proposed actions.
- [verifier.py](../src/execution/verifier.py) checks interaction success and evaluates supported outcome assertions using condition-based polling.
- [retry_manager.py](../src/execution/retry_manager.py) distinguishes dispatch/outcome states and blocks automatic retries for state-changing, destructive, and unknown-outcome actions. Safe retries are bounded.
- [completion_gate.py](../src/execution/completion_gate.py) is the sole completion authority.
- [action_logger.py](../src/execution/action_logger.py) writes validated structured logs, assertions, retry/error information, and token telemetry with redaction.
- [llm_client.py](../src/orchestration/llm_client.py) defines an injectable `LLMClient` protocol and an OpenAI-compatible client implemented with `urllib.request`; it sends the compact `LLMResponse` JSON Schema, requests JSON-object mode, sets explicit JSON and User-Agent headers, validates returned JSON as `LLMResponse`, redacts validation diagnostics, and records token usage. Follow-up resilience includes a 1024-token output cap, bounded `Retry-After`/exponential-backoff retries for HTTP 429, bounded retries for HTTP 502/503/504 and URL errors, and optional fallback models. Provider error bodies are parsed safely and sanitized before errors are raised; credentials and authorization headers are never included in diagnostics.
- [orchestrator.py](../src/orchestration/orchestrator.py) coordinates the injected browser, snapshot, locator, policy, verification, retry, completion, logging, and LLM components. It checks allowed navigation, waits up to five seconds for document readiness after initial navigation and URL changes, refreshes after relevant DOM changes, re-resolves planned targets after snapshots shift, revalidates locators before actions, supplies only workflow-authorized `value_ref` names to the LLM, prunes prior element blocks from history, and closes browser resources in teardown. Action steps retain the URL from before dispatch, while assertions retain the URL at verification time. The policy layer rejects references outside the workflow’s allowed list.

**Milestone test result:** 81 tests passed, with the live integration test deselected at that checkpoint. Later regression coverage and current full-suite results are recorded below.

### Phase 5 — typed compiler, CLI and E2E

[ir_builder.py](../src/compiler/ir_builder.py) accepts only `COMPLETE` logs with successful, verified actions and passing assertions. It rejects missing required assertions/locators and invalid secret-reference names. It maps logged selectors into typed locator definitions, keeps page-owned locators in their Page Objects, and groups identical selectors used across multiple pages into the shared component. Generated tests dispatch directly to the owning page unless a locator is genuinely shared. Assertions retain their verification-time page, and the original start URL is stored in the execution log and is the same source for both `run` and `compile`; older logs without it fall back to their first verified step URL.

[compiler.py](../src/compiler/compiler.py) renders `page_object.j2`, `component.j2`, `test_script.j2`, and `conftest.j2` deterministically. Generated tests use explicit Selenium waits, cover the supported assertion operators, use environment lookups for secret references, default to headless Chrome, set the Chrome window to 1440x900, and always quit the WebDriver. Generated Page Objects and Components scroll click targets to the viewport center and retry real Selenium clicks after transient interception or stale-element errors; a persistent interception remains an error rather than being bypassed with JavaScript click dispatch. Page-owned locators dispatch to their own Page Objects; only locators shared across pages dispatch through a reusable component. `run` and `compile` normalize `start_url` through the same serialized execution-log path. The output structure is:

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
- `serve`: launch the local FastAPI workbench at `127.0.0.1:8080` by default, with optional host/port overrides.
- `run` also accepts `--llm-fallback-models` as a comma-separated model list.

[mock_portal_server.py](../tests/fixtures/mock_portal_server.py) uses only Python’s standard library (`http.server` and threading). It simulates a login form, validation, an orders dashboard, status filtering, and dynamic DOM updates. The sample input is [pending_orders_workflow.json](../examples/pending_orders_workflow.json).

Two independent E2E tests cover compiler-only execution and the full real-browser workflow. The full workflow uses a deterministic scripted LLM and local test credentials, verifies completion and saved telemetry, compiles the log, validates the suite, checks generated files for secret leakage, and runs the generated pytest suite without an LLM.

### Post-phase hardening and reliability work

The following refinements were made after the initial Phase 1–5 implementation. They preserve the v3.1 contracts. The Web Workbench uses the explicitly pinned web dependencies listed in Section 6; the other hardening items did not change `requirements.txt` or the trusted locator-rule JSON.

- **LLM boundary and API transport:** OpenAI-compatible requests include `Accept: application/json`, `User-Agent: ai-qa-agent/1.0`, `response_format: {"type":"json_object"}`, and `max_tokens: 1024`. The system prompt embeds the compact schema returned by `LLMResponse.model_json_schema()` and tells the model not to emit extra authority fields, completion statuses, XPath, HTML, or raw secret templates. It also distinguishes visible-text assertions from `aria-label` checks and discourages speculative assertions.
- **Rate limits and provider failures:** HTTP 429 responses honor numeric `Retry-After` values up to 60 seconds with a 0.5-second buffer, or use 2/4/8-second exponential waits with small jitter when the header is absent. Retries are bounded to three per model; longer daily-quota waits and exhausted retry windows advance to configured fallback models. HTTP 502/503/504 and network URL errors receive bounded transient retries. Provider messages are parsed safely, redacted, and included with status information in raised errors. The test suite verifies behavior with mocked HTTP responses; it does not claim a live rate-limit test against an external provider.
- **Page readiness and URL ownership:** Initial navigation and detected URL changes poll `document.readyState` for up to five seconds, with graceful return for existing fakes that do not implement the script. After a URL change, the domain is revalidated and a destination snapshot is extracted before subsequent planned elements/assertions are considered. Action records keep the source URL; assertions keep their verification-time URL.
- **Viewport and obstruction handling:** Discovery and generated standalone runs use a consistent 1440x900 desktop viewport. Pre-action validation scrolls off-screen targets to the viewport center before checking the click point. Distillation reports off-viewport separately from overlays, while a genuine covering overlay remains an obstruction. The failure reason is stored in the structured log and escalated instead of becoming an unhandled locator exception.
- **Repeated controls and compact prompt payloads:** The distiller derives `item_context` from a repeating card/row and separately records header/nav/main/sidebar/footer landmarks without changing `accessible_name` or `context_container` semantics. Ambiguous Tier-6 text locators can be scoped to unique stable ancestors and are retained only when the generated XPath verifies as unique. Repeated labels are disambiguated in payload rows. The snapshot formatter deduplicates identical locator/metadata entries, ranks rows by workflow-goal relevance while placing footer/tag-cloud items after other landmarks on ties, preserves original IDs, caps output at 120 rows, and reports the omitted count. XPath/raw-HTML leakage checks remain enabled.
- **Whitespace-normalized semantic validation:** The distiller, MCP snapshot boundary, pre-action live-state script, and Python semantic validator normalize accessible/text values before comparison. This allows option labels and multi-line button/link names to match reliably without weakening tag, role, or context checks.
- **Search and form-control reliability:** Native input buttons use `@value` and `@title` in Tier-6 matching, and ambiguous duplicate controls can be scoped to unique stable ancestors such as forms, landmarks, stable IDs, data attributes, or structural classes. Text/search inputs and textareas use matching accessible-name fallbacks after ARIA/associated labels/placeholder: title, static HTML `value`, then a humanized non-dynamic `name`/`id`. The live pre-action semantic check uses the same order and the static attribute value so typing does not invalidate the label. For typing/filling/searching/submitting goals, matching input, textarea, select, and button controls receive prompt-priority boosts without changing element IDs, deduplication, landmark tie-breaking, the 120-row cap, omitted counts, or leak checks. Live fixture coverage checks two duplicate Search submit controls in separate forms and search inputs with each fallback type.
- **SPA anchor action semantics:** An anchor with no `href` is treated as an in-page JavaScript trigger on an already validated trusted page. The current-page policy check, browser navigation guard where supported, and post-click destination check remain active; unsafe schemes and untrusted external destinations remain blocked.
- **Pre-dispatch action/target checks and diagnostics:** Before Selenium dispatch, fill targets must be editable inputs/textareas or text-entry roles, and select targets must be `<select>` or combobox elements. Invalid proposals receive a redacted `error_reason` in the progress event and turn-history summary, then replan on the next turn without dispatching or prematurely failing the workflow. Terminal execution failures now retain a non-null sanitized `error_reason` in both the structured action log and progress event. Tests exercise fill-on-link rejection, select-on-input rejection, Turn-2 recovery, and failure logging.
- **Resolved model visibility:** `LLMResult.model` records the responding model after retries/fallback; proposal progress events include that model name so the Workbench trace identifies when a fallback answered. Mocked tests cover quota fallback and 502/503/504 fallback paths.
- **Reliable headed Chrome and standalone click handling:** Headless remains the default (`AI_QA_HEADLESS=1`). Headed discovery/replay positions and focuses the 1440x900 Chrome window at `(40,40)`; the opt-in replay hold defaults to zero and is set briefly for visible demos. Windows replay cleanup terminates the child process tree on timeout/error. Generated click methods poll using `self.timeout`, scroll to the center, retry interception/staleness, and preserve the final interception or timeout cause.
- **Local Web Inspection, Script Review, and Live Demo Workbench:** Added `src/web/app.py`, `service.py`, `schemas.py`, and static HTML/CSS/JavaScript served without a frontend build step. The `serve` CLI exposes presets, run creation/history/state, SSE progress, page-wise verified XPath groups, action logs, contained generated-file reads, ZIP downloads, and pytest replay output. Discovery/replay browser sessions are serialized; per-run domain scope is held in memory and does not rewrite trusted config. `llm_api_key` and secret values are kept in per-run memory and passed only to the appropriate process environment; sanitized metadata and API responses never contain those values. Replay runs standalone pytest with zero LLM tokens and can request headed Chrome. `xpaths` degrades gracefully to recorded action-log locators before IR generation, and failed-run telemetry is synchronized from the action log. Path traversal and symlink escapes are rejected. The single-page UI includes launcher/history, telemetry, progress, page-wise locators, generated scripts, and a visible-browser demo tab.
- **Native input buttons:** `<input type="button|submit|reset">` controls are distilled with implicit `button` role and accessible names resolved consistently from ARIA naming, `value`, and `title`, with default submit/reset names where applicable. Stable ID and semantic-tier locators can target their value labels, and live pre-action checks apply matching role/name logic.
- **Demowebshop-style browser regressions (Dec 13):** Added checks for newline-formatted product sort `<select>` names, duplicate `Books` links in top navigation and sidebar containers, footer/tag-cloud pressure at the 120-row prompt cap, and value-labeled `<input type="button">` controls. The input button is expected to retain its stable-ID XPath, `button` role, `"Add to cart"` name, and a readable prompt row. The live Selenium/MCP test runs these DOM cases against a local fixture in a real browser; it does not claim that the public Demowebshop website was exercised.
- **Snapshot refresh safety:** At each LLM turn, the original metadata for every planned action/assertion target is captured. Following a mutation or navigation refresh, a target is resolved only by a unique exact XPath or a unique semantic identity. If it cannot be resolved uniquely, execution stops that stale plan and requests a fresh plan rather than reusing an integer ID that may now refer to another element.
- **Assertions, logs, and compilation:** Null assertion operators/expected values receive deterministic command-appropriate defaults. Assertions remain tied to visible DOM text rather than `aria-label`. Unexpected exceptions persist a `FAIL` log before propagating. Generated tests use page-owned objects unless a selector is genuinely shared, and direct log compilation matches compilation from the serialized-log round trip.
- **Fail-closed action risk and retry dispatch:** Unknown or ambiguous clicks are classified as `state_changing`; destructive cues take precedence over safe-link metadata. Only verified same-origin or trusted-allowlist anchor links can qualify as `read_only`. Retry decisions distinguish `never_dispatched`, `dispatched_outcome_confirmed`, and `dispatched_outcome_unknown`; an unknown outcome is never retried, and terminal escalation status is propagated without another execution turn.
- **Prompt URL privacy and navigation validation:** The snapshot prompt formatter strips URL userinfo and fragments and redacts all query values while retaining parameter names. This is separate from live navigation and URL verification. Click targets with discoverable `href` values are resolved and validated against the current origin and trusted domain allowlist before dispatch. A browser-side capture-phase guard provides defense-in-depth, with post-navigation validation retained.
- **Completion loop and multi-page planning:** Passed assertion IDs are assigned only on successful verifications. Turn history retains a bounded summary of completed steps, assertion counts, action/assertion outcomes, and completion-gate reasons. Unresolved errors fail fast on completion proposals, and two stagnant completion proposals with the same gate reason stop as `NEED_HUMAN` (or `FAIL` if unresolved errors exist). The LLM prompt requires current-page assertions and navigation clicks to occur in separate turns and forbids repeating already-passed work.
- **Authoritative project guidance and cleanup:** `.github/copilot-instructions.md` now points to this v3.1 TDD as the single source of project requirements. The accidental `rcmodelsaction_log.py` artifact was removed, and `pytest.ini` is saved as UTF-8 without a BOM.
- **Examples and regressions:** The repository includes local portal, pending-orders, SauceDemo, and multi-page workflow examples. Focused regression tests cover retry/backoff/fallback and credential redaction; page-settle behavior; changed/disappeared target handling; item context, landmark retention and payload bounds; desktop viewport configuration; page-owned POM routing; assertion defaults; and error-log persistence.

No Pydantic v3.1 contract was weakened. The trusted configuration and `config/locator_rules.json` were not changed during the Workbench or subsequent browser/orchestration hardening.

## 5. Repository implementation inventory

### Configuration and CLI

- [config/settings.py](../config/settings.py)
- [config/locator_rules.json](../config/locator_rules.json)
- [main.py](../main.py)
- [pytest.ini](../pytest.ini)
- Workflow examples: [local_portal_workflow.json](../examples/local_portal_workflow.json), [pending_orders_workflow.json](../examples/pending_orders_workflow.json), [saucedemo_workflow.json](../examples/saucedemo_workflow.json), [pta_multipage_workflow.json](../examples/pta_multipage_workflow.json)

### Source modules

- **Models:** [workflow.py](../src/models/workflow.py), [llm_contract.py](../src/models/llm_contract.py), [action_log.py](../src/models/action_log.py), [ir.py](../src/models/ir.py)
- **Browser:** [dom_distiller.js](../src/browser/dom_distiller.js), [locator_engine.py](../src/browser/locator_engine.py), [snapshot_manager.py](../src/browser/snapshot_manager.py), [mcp_client.py](../src/browser/mcp_client.py)
- **Execution:** [policy_engine.py](../src/execution/policy_engine.py), [verifier.py](../src/execution/verifier.py), [retry_manager.py](../src/execution/retry_manager.py), [completion_gate.py](../src/execution/completion_gate.py), [action_logger.py](../src/execution/action_logger.py)
- **Orchestration:** [llm_client.py](../src/orchestration/llm_client.py), [orchestrator.py](../src/orchestration/orchestrator.py)
- **Compiler:** [ir_builder.py](../src/compiler/ir_builder.py), [compiler.py](../src/compiler/compiler.py), [validator.py](../src/compiler/validator.py)
- **Workbench:** [app.py](../src/web/app.py), [service.py](../src/web/service.py), [schemas.py](../src/web/schemas.py), [static UI](../src/web/static/)
- **Templates:** [page_object.j2](../templates/page_object.j2), [component.j2](../templates/component.j2), [test_script.j2](../templates/test_script.j2), [conftest.j2](../templates/conftest.j2)

### Tests and fixtures

- Unit tests: [test_models.py](../tests/unit/test_models.py), [test_browser_intelligence.py](../tests/unit/test_browser_intelligence.py), [test_mcp_client.py](../tests/unit/test_mcp_client.py), [test_llm_client.py](../tests/unit/test_llm_client.py), [test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py), [test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py), [test_web_workbench.py](../tests/unit/test_web_workbench.py)
- Live MCP integration: [test_mcp_live.py](../tests/integration/test_mcp_live.py)
- E2E: [test_compiler_e2e.py](../tests/e2e/test_compiler_e2e.py), [test_full_workflow_e2e.py](../tests/e2e/test_full_workflow_e2e.py)
- Fixture: [mock_portal_server.py](../tests/fixtures/mock_portal_server.py)

## 6. Dependency and environment record

The current [requirements.txt](../requirements.txt) keeps the core dependencies pinned and includes the pinned FastAPI workbench stack. The workbench dependencies were added for that feature; later reliability changes did not modify the manifest:

```text
pydantic==2.14.4
selenium==4.55.0
mcp==2.3.0
Jinja2==3.1.6
pytest==9.2.0
pytest-html==4.2.0
pytest-asyncio==1.5.0
fastapi==0.168.0
httpx==0.29.0
uvicorn==0.56.0
```

The MCP server is pinned separately in trusted configuration to `@angiejones/mcp-selenium@0.2.3`. No Flask or unpinned dependency was introduced. Tests were run in the repository virtual environment on Windows with Python 3.12.5.

## 7. Verification record

Latest verification commands and results:

| Command | Result |
|---|---:|
| `.venv\Scripts\python.exe -m pytest -v` | 187 passed |
| `node --check src\browser\dom_distiller.js` | Passed |
| `git diff --check` | Passed |

The full suite includes the live MCP integration test and both E2E tests; all passed. The full-workflow E2E asserted:

| Telemetry field | Value |
|---|---:|
| `input_tokens` | 100 |
| `output_tokens` | 32 |
| `llm_calls` | 4 |
| `retry_tokens` | 0 |

It also confirmed `COMPLETE` status, passing assertions, a redacted saved action log, no hardcoded test password in generated Python, and successful standalone generated-suite execution.

Standalone generated suites that rely on `value_ref` credentials still require the corresponding environment variables to be set before execution. The LLM rate-limit, fallback, and redaction cases are tested with mocked provider responses; no external provider quota behavior was exercised in the latest suite.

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
- The new 429/5xx/network retry behavior and model fallback are covered by unit tests with mocked responses; live provider-specific retry-header and fallback compatibility remain deployment checks.
- `pytest-html` remains pinned but automated HTML report generation is not wired into the CLI.
- No production-readiness claim is made. The TDD’s Gate 2 hardening—including sandboxed execution, expanded browser contexts, concurrency, and broader evaluation—remains future work.

At the time this report was prepared, implementation changes were present in the working tree and had not been committed.

## 9. Team handoff

Recommended review sequence:

1. Read the [TDD](./ai_qa_agent_tdd.md) and this report together, paying particular attention to the validation-pipeline and Gate 2 notes above.
2. Review trusted configuration and contract boundaries first, then browser/MCP execution, governance/orchestration, and compiler output.
3. Re-run `.venv\Scripts\python.exe -m pytest -v` in the team’s intended environment. The live integration and E2E tests require the pinned npm MCP server and a working headless Chrome setup; separately compiled suites may additionally require environment-backed test credentials.
4. Before production use, prioritize sandboxing generated tests, verifying screenshot redaction, broadening repeatability/security evaluations, and deciding whether the TDD’s separate history/state modules and HTML reporting are required.
