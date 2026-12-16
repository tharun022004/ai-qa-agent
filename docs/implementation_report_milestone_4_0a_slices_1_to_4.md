# Implementation Report: AI QA Agent — Milestone 4.0a (Slices 1–4)

**Prepared:** 2026-12-16
**Project:** Low-Token AI Automation Script Generator  
**Specification:** [Implementation Plan v4.1](./ai_qa_agent_v4_1_implementation_plan.md)  
**Prior baseline report:** [Phases 1–5 Implementation Report](./implementation_report_phase_1_to_5.md)  
**Repository guidance:** [AGENTS.md](../AGENTS.md) and [Copilot instructions](../.github/copilot-instructions.md)  
**Branch & verified merge SHA:** `main` / `feat/v4-0a-core-hardening` merged at `9242e0f` (`merge-base 56e4a72b`, Slices 1–4 `0227508`, Workstream 4 `c8b8980`)
**Status:** Milestone 4.0a (Slices 1–4 + Workstream 4 two-stage benchmark harness and Stage A live headless Chrome verification) is complete and merged (`9242e0f`, **258 passed** user-reported locally). Stage B live LLM discovery benchmark runs are deferred/optional via `tests/benchmark/runner.py`, and Milestone 4.0b is actively underway on `feat/v4-0b-java-repo-integration`.

## 1. Executive summary

Building on the Gate 1 baseline documented in [implementation_report_phase_1_to_5.md](./implementation_report_phase_1_to_5.md) (`56e4a72b3eb806091d6d508d9126e2a3154f4a85`, **187 passed**), Milestone 4.0a Slices 1–4 harden core orchestration reliability, authorization governance and execution isolation, multi-layer browser intelligence, and privacy-preserving visual fallback without altering protected configuration or adding external dependencies:

- **Slice 1 (Workstream 1):** Pinned-model fallback with `Retry-After` capping, single state-changing action per turn, deterministic `fill`-batch eligibility and DOM-mutation auto-split, modal-scoped compact snapshots (`90` default / `150` retry rows), structured `ACTION_LEDGER` turn history, and 3-state business reconciliation (`CONFIRMED_COMPLETED`, `CONFIRMED_NOT_EXECUTED`, `UNKNOWN`).
- **Slice 2 (Workstream 3):** Untrusted-data prompt isolation, a 5-tier Authorization Matrix paired with typed `AllowedMutation` scopes, a deterministic 6-step human approval gate (with SHA-256 `action_hash` verification and Workbench async UI/API), and 3-stage security separation between static validation (`trusted_for_execution=False`), egress-restricted container replay, and developer-confirmed local headed Chrome replay.
- **Slice 3 (Workstream 2, Layers 1–3):** Four-layer browser intelligence spanning DOM distillation, `accessibility://current` + JS fallback, typed `ContextHop` chains (`iframe` and CSS-only `shadow` hops), bounded virtualized table discovery with honest identity signaling, `BrowserCapabilityMatrix` truthfulness reporting, and `ContextHop`-aware Jinja2 Page Object / Component compilation with guaranteed `finally` `default_content()` cleanup.
- **Slice 4 (Workstream 2, Layer 4):** Gated read-only visual fallback (`max_visual_fallbacks = 2`) backed by an isolated `OpenAICompatibleVisionClient`, in-memory PNG capture (`output_path=None`), and a pure-Python fail-closed `PIIScreenshotRedactor` that masks password/PII/financial/notification/secret regions locally and escalates to `NEED_HUMAN` on any uninspectable surface or format/DPR mismatch.

- **Workstream 4 (`c8b8980`):** Two-Stage Benchmark Harness (`tests/benchmark/`: deterministic two-port `StageAFixtureCluster`, `ZeroTokenReplayAuditor` + subprocess audit plugin, separated Stage B scorecards with 95% Wilson CIs, Git SHA pinning, and live Chrome + MCP Stage A tests passing `6/6` scenarios with honest `BrowserCapabilityMatrix` evaluation).

The core safety boundary is preserved throughout: the LLM proposes bounded JSON actions only, while deterministic Python code authorizes, executes, reconciles, verifies, and compiles them. Verified via `git diff 56e4a72b..9242e0f -- config/settings.py config/locator_rules.json requirements.txt`, protected config and [requirements.txt](../requirements.txt) are completely untouched (**zero new dependencies**). User-reported local verification at `9242e0f` completed with **258 passed** (combining non-integration tests, `test_benchmark_harness.py`, and Stage A live Chrome fixtures), extending the `0227508` non-integration baseline (**246 passed, 2 deselected**), with clean `node --check src\browser\dom_distiller.js` and clean `git diff --check`.

## 2. Scope and implementation status

| Slice / Workstream | Commit | Scope delivered | Status |
|---|---|---|---|
| Baseline Pin & Governance | `9a276eb` | Added `AGENTS.md` and `ai_qa_agent_v4_1_implementation_plan.md` pinned to baseline `56e4a72b` | Complete |
| Slice 1 (Workstream 1) | `06675a6` | Pinned-model fallback, `HistoryManager` action ledger, single `click`/`select` per turn, `fill`-batch eligibility, modal-scoped snapshots, 3-state reconciliation | Complete |
| Slice 2 (Workstream 3) | `ad18b54` | Prompt-injection framing, 5-tier Authorization Matrix + `AllowedMutation`, 6-step human approval gate + Workbench endpoints/UI, Stage 1/2 isolation & egress rules | Complete |
| Slice 3 (Workstream 2, L1–L3) | `5e2dfa1` | `ContextHop` IR/log contracts, CSS-only Shadow DOM, `accessibility://current` + JS fallback, cross-origin iframe switching, bounded virtualized tables, `BrowserCapabilityMatrix`, `ContextHop` compiler templates | Complete |
| Slice 4 (Workstream 2, L4) | `0227508` | Gated read-only `VisionClient`, pure-Python fail-closed `PIIScreenshotRedactor`, `extractSensitiveRegions()` + `collectVisualControls()`, in-memory screenshot guard, `VisualRedactionRecord` telemetry | Complete |
| Workstream 4 | `c8b8980` / `9242e0f` | Two-stage empirical benchmark (`tests/benchmark/`: two-origin `StageAFixtureCluster`, `ZeroTokenReplayAuditor`, Stage A live Chrome/MCP fixtures `6/6` passed, Stage B scorecard harness) | Stage A Complete; Stage B Live LLM Pending |
| Milestone 4.0b | Active (`feat/v4-0b-java-repo-integration`) | `tree-sitter-java` + SQLite FTS5 repo indexer, Verified Flow Registry (`config/flow_registry.json`), 4-layer locator deduplication, Java compiler backend, parser-aware `.patch` workflow | In Progress (Slices 1–2 Complete) |

Out of scope for Milestone 4.0a Slices 1–4: any Java repository indexing or Java code generation (strictly deferred to Milestone 4.0b), cross-browser drivers beyond Chrome, distributed/multi-tenant server deployment of the local Workbench, and live external provider quota testing.

## 3. Architecture and end-to-end flow

1. `WorkflowInput` is validated against strict Pydantic v2 contracts in [workflow.py](../src/models/workflow.py), including optional typed `AllowedMutation` entries (`operation`, `resource_type`, `permitted_scope`, `approval_required`) and uppercase `value_refs`. Trusted `allowed_domains`, `mcp_server_command`, and `timeout_defaults` continue to load exclusively from [settings.py](../config/settings.py).
2. [Orchestrator](../src/orchestration/orchestrator.py) opens an isolated Selenium MCP session via [mcp_client.py](../src/browser/mcp_client.py) at `1440x900`, navigates to `start_url`, validates domains post-transition, and polls `document.readyState` before snapshotting.
3. Four-layer discovery executes across [dom_distiller.js](../src/browser/dom_distiller.js) and [mcp_client.py](../src/browser/mcp_client.py):
   - **Layer 1 (DOM):** Distills visible, enabled, interactable elements, landmarks, `item_context`, `context_container`, and non-default state flags (`checked`, `selected`, `expanded`, `in-modal`, `required`, `disabled`, `in-shadow`, `in-iframe`).
   - **Layer 2 (Accessibility):** Queries `accessibility://current` via MCP resource read when available (`mcp_resource`), or falls back deterministically to JS ARIA inspection (`js_fallback`) for roles, names, `aria-expanded`, `aria-controls`, and `aria-activedescendant`.
   - **Layer 3 (`ContextHop` & Virtualization):** Recursively inspects open Shadow DOM (CSS-only `buildCssLocator`) and same-origin iframes (depth cap `6`), switches driver frames with `finally: switch_to_default_content()` for reachable top/parent cross-origin iframes (skipping `inside_shadow` cross-origin iframes), flags `closed_shadow_hosts`, detects `virtualized_containers` (with bounded `discover_virtualized_rows()`), and updates `BrowserCapabilityMatrix`.
   - **Layer 4 (Gated Read-Only Visual Fallback):** When `vision_client` is configured and deterministic triggers fire (`target_match_failed`, `canvas_or_image_control_detected`, `closed_shadow_or_unresolvable_widget`, or `repeated_deterministic_failures >= 2`) within `max_visual_fallbacks = 2`, the orchestrator extracts local sensitive-region geometry (`extractSensitiveRegions()`), captures in-memory PNG bytes (`capture_in_memory_screenshot_bytes()`), runs fail-closed local masking in [PIIScreenshotRedactor](../src/browser/pii_redactor.py), and calls [VisionClient](../src/orchestration/vision_client.py) without altering the pinned primary planner model.
4. [SnapshotManager](../src/browser/snapshot_manager.py) emits compact XPath-free payloads (`ID|tag|label|[state]`) bounded to `90` rows (`150` on retry turns), scoping to visible active modals (`MODAL_SCOPE: active_dialog_only`) on non-retry turns and summarizing omitted counts by landmark.
5. [OpenAICompatibleLLMClient](../src/orchestration/llm_client.py) sends the framed prompt (separating `<<<UNTRUSTED_PAGE_ELEMENTS_START>>>...<<<UNTRUSTED_PAGE_ELEMENTS_END>>>`, optional `<<<UNTRUSTED_VISUAL_HINT_START>>>...<<<UNTRUSTED_VISUAL_HINT_END>>>`, and `TRUSTED_WORKFLOW_SCOPE`) to `pinned_model` (`temperature: 0`). On HTTP `429` (`Retry-After` capped by `max_retry_after_seconds`) or transient `502`/`503`/`504`/network exhaustion, it transitions along `fallback_models`, pins `active_model`, and records `ModelTransitionRecord` entries.
6. [LLMResponse](../src/models/llm_contract.py) and `Orchestrator` enforce at most one `click`/`select` per turn and validate `fill`-batch eligibility (`_check_fill_batch_eligibility()`), automatically splitting batches on field dependencies, mixed form scopes, or mid-batch `mutation_version` bumps.
7. Before dispatch, [LocatorEngine](../src/browser/locator_engine.py) and `mcp_client.revalidate_in_context()` check uniqueness, visibility, enabled status, obstruction, semantics, and context-chain CSS compliance. [PolicyEngine](../src/execution/policy_engine.py) evaluates the 5-tier Authorization Matrix. Actions requiring human approval enter the 6-step pause-and-verify gate (binding SHA-256 `action_hash`, human-only `approver_id`, and frozen `ApprovalRecord`).
8. Browser actions dispatch in-context when `context_chain` is non-empty (guaranteeing `default_content()` reset). Any `dispatched_outcome_unknown` failure invokes `Verifier.reconcile_unknown_outcome()` across 5 prioritized signals into `CONFIRMED_COMPLETED`, `CONFIRMED_NOT_EXECUTED`, or `UNKNOWN`; `RetryManager.decide_reconciled()` permits automatic retry **only** on `CONFIRMED_NOT_EXECUTED` when non-destructive and `idempotent_permitted=True` (otherwise escalating `UNKNOWN` to `NEED_HUMAN`).
9. [CompletionGate](../src/execution/completion_gate.py) remains the sole `COMPLETE` authority. [ActionLogger](../src/execution/action_logger.py) persists redacted `WorkflowExecutionLog` JSON including `context_chain`, `reconciliation_outcome`, `model_transitions`, `approvals`, and `visual_*` audit records.
10. [IRBuilder](../src/compiler/ir_builder.py) and [Compiler](../src/compiler/compiler.py) generate deterministic Python Page Objects (`pages/*.py`) and `SharedUiComponent` (`components/*.py`) with `_enter_context()`, `_with_context()`, and `finally: driver.switch_to.default_content()` cleanup. [Validator](../src/compiler/validator.py) marks Stage 1 checks `trusted_for_execution=False`, while Stage 2 executes replay either inside a restricted non-root Docker container (`ContainerReplayRunner`) or local Chrome with PAC/host-resolver egress controls and explicit `developer_confirmed=True` gating for headed mode in [WorkbenchService](../src/web/service.py).

### Trust and data boundaries

- **Untrusted vs. trusted prompt framing:** Page elements (`<<<UNTRUSTED_PAGE_ELEMENTS_*>>>`) and visual hints (`<<<UNTRUSTED_VISUAL_HINT_*>>>`) are explicitly delimited and sanitized (including delimiter-spoof stripping via `_neutralize_visual_hint_text()`), separate from `TRUSTED_WORKFLOW_SCOPE` (`AUTHORIZED_VALUE_REFS`, `TRUSTED_ALLOWED_MUTATIONS`).
- **LLM & Vision authority:** Neither `LLMClient` nor `VisionClient` can approve actions, mutate `allowed_mutations`, authorize `COMPLETE`, or execute browser commands. Vision runs strictly read-only on locally redacted PNGs and never changes the planner's `pinned_model`.
- **Approval integrity:** `PolicyEngine.compute_action_hash()` binds `run_id`, `command`, `element_id`, `target`, `page_url`, `risk_tier`, and redacted parameters; `verify_approval_record()` rejects agent/system identities (`llm`, `agent`, `model`, `assistant`, `system`, `ai`, `bot`, `auto`, `self`) and hash/run mismatches.
- **Screenshot PII privacy:** `dom_distiller.js` never receives resolved secrets from Python; instead, Python matches `SecretRedactor._secrets` against bounded `text_candidates` locally, strips all non-`IHDR`/`IDAT`/`IEND` PNG chunks, and fails closed (`PIIRedactionBlockedError` -> `NEED_HUMAN`) on any uninspectable surface, unsupported PNG encoding, or DPR mismatch.
- **Execution isolation:** Stage 1 static validation explicitly sets `trusted_for_execution=False`. Stage 2 replay strips `OPENAI_API_KEY` and `DOCKER_HOST`, enforces PAC + `--host-resolver-rules` egress rules blocking RFC1918/loopback/metadata hosts, and requires explicit `developer_confirmed=True` before launching local headed Chrome.

## 4. Slice-by-slice implementation detail

### Slice 1 — deterministic orchestration and 3-state business reconciliation (`06675a6`)

Slice 1 hardens Workstream 1 across [llm_client.py](../src/orchestration/llm_client.py), [history_manager.py](../src/orchestration/history_manager.py), [orchestrator.py](../src/orchestration/orchestrator.py), [snapshot_manager.py](../src/browser/snapshot_manager.py), [dom_distiller.js](../src/browser/dom_distiller.js), [verifier.py](../src/execution/verifier.py), [retry_manager.py](../src/execution/retry_manager.py), and [policy_engine.py](../src/execution/policy_engine.py):

- **Session-pinned fallback:** `OpenAICompatibleLLMClient` tracks `pinned_model`, `active_model`, `fallback_models`, and `max_retry_after_seconds` (`60.0s`). HTTP `429` waits honor `Retry-After` only up to `max_retry_after_seconds` before transitioning; `ModelTransitionRecord` logs `turn`, `from_model`, `to_model`, `reason`, `http_status`, `retry_count`, and `timestamp`.
- **Action-budget & batch safety:** `LLMResponse.validate_single_state_changing_action()` caps `click`/`select` to `<= 1` per turn. `Orchestrator._check_fill_batch_eligibility()` permits multi-`fill` batches only for contiguous leading fills in a single `form*` `context_container` with unique IDs/locators (`match_count == 1`) and no dependency/navigation flags; any mid-batch `mutation_version` bump aborts remaining fills and any trailing `click`/`select` to replan cleanly.
- **Compact modal-scoped snapshots & Action Ledger:** `dom_distiller.js` adds `isVisibleModalContainer()` and `getActiveModalRoots()` (ignoring hidden/inert/zero-size/off-viewport shells) plus `getStateFlags()`. `SnapshotManager` uses `DEFAULT_LLM_ELEMENT_ROWS = 90` (`RETRY_LLM_ELEMENT_ROWS = 150`), filters to active modal elements on non-retry turns (`MODAL_SCOPE: active_dialog_only`), and appends `ELEMENTS_OMITTED` landmark counts. `HistoryManager` maintains sliding turn summaries (`max_turn_entries=5`) and a structured `ACTION_LEDGER` (`max_ledger_entries=20`).
- **3-state reconciliation & conservative retry:** `Verifier.capture_reconciliation_baseline()` and `reconcile_unknown_outcome()` check (1) new transaction/record IDs, (2) optional `state_probe`, (3) target record list growth/rejection, (4) explicit completion/rejection alerts, and (5) `fill`/`select` live control values—never inferring submit-click completion or non-execution from absent banners alone. `RetryManager.decide_reconciled()` retries only `CONFIRMED_NOT_EXECUTED` when `risk != "destructive"` and `PolicyEngine.is_idempotent_retry_permitted()` returns `True`.
- **Backward compatibility & audit hardening:** `TokenTelemetry` remains strictly 4 integer fields; `VerifiedActionStep.reconciliation_outcome` defaults to `None`; legacy tuple/model `LLMClient` returns remain supported.

### Slice 2 — security hardening, authorization matrix, approval gate, and 3-stage isolation (`ad18b54`)

Slice 2 implements Workstream 3 across [workflow.py](../src/models/workflow.py), [action_log.py](../src/models/action_log.py), [policy_engine.py](../src/execution/policy_engine.py), [orchestrator.py](../src/orchestration/orchestrator.py), [validator.py](../src/compiler/validator.py), [conftest.j2](../templates/conftest.j2), and [src/web/](../src/web/service.py):

- **Typed authorization & prompt-injection defense:** `WorkflowInput` adds `allowed_mutations: list[AllowedMutation]`. `PolicyEngine.evaluate_authorization()` evaluates 5 tiers (`read_only`, `reversible_ui`, `ordinary_state_changing`, `sensitive_state_changing`, `destructive_irreversible`) against command, label, context container, item context, modal state, URL, and `allowed_mutations`. Ambiguous labels (`"Confirm"`, `"Save"`, `"Proceed"`) escalate when context indicates sensitive/destructive targets. Untrusted webpage text is framed inside `<<<UNTRUSTED_PAGE_ELEMENTS_*>>>` and never modifies `TRUSTED_WORKFLOW_SCOPE`.
- **6-step human approval gate & Workbench lifecycle:** Actions requiring approval pause prior to dispatch (`WAITING_APPROVAL`), display masked parameters, target label, sanitized URL, context, and expected impact, require a valid human `approver_id` via `approval_callback` or `POST /api/runs/{run_id}/approval`, record frozen `ApprovalRecord` entries in `WorkflowExecutionLog.approvals`, and verify `run_id`, `action_hash`, and `decision == "approved"` before resuming. `WorkbenchService` cancels and clears `approval_future`/`pending_approval` in `finally` on completion or task cancellation.
- **3-stage execution isolation:** `Validator.validate()` returns `ValidationReport(stage="static_validation", trusted_for_execution=False)`. `build_egress_rules()` generates `--host-resolver-rules` (`MAP * ~NOTFOUND`, excluding allowlisted non-metadata/non-private hosts) and base64 `--proxy-pac-url` wired into [conftest.j2](../templates/conftest.j2). `ContainerReplayRunner` fails closed when Docker is unavailable (`HTTP 503`), strips `OPENAI_API_KEY`/`DOCKER_HOST`, mounts `/workspace:ro`, drops all capabilities (`--cap-drop=ALL`, `--read-only`, `--user 65534:65534`, `--pids-limit 128`), and local headed replay requires `developer_confirmed=True` (`HTTP 403` otherwise).
- **Backward compatibility:** Empty `allowed_mutations` preserves legacy goal-only ordinary state-changing mode while still gating `sensitive_state_changing` and `destructive_irreversible` actions.

### Slice 3 — multi-layer browser intelligence, `ContextHop`, and capability matrix (`5e2dfa1`)

Slice 3 implements Workstream 2 Layers 1–3 across [ir.py](../src/models/ir.py), [action_log.py](../src/models/action_log.py), [capability_matrix.py](../src/browser/capability_matrix.py), [locator_engine.py](../src/browser/locator_engine.py), [dom_distiller.js](../src/browser/dom_distiller.js), [mcp_client.py](../src/browser/mcp_client.py), [snapshot_manager.py](../src/browser/snapshot_manager.py), [ir_builder.py](../src/compiler/ir_builder.py), [compiler.py](../src/compiler/compiler.py), [page_object.j2](../templates/page_object.j2), and [component.j2](../templates/component.j2):

- **Typed `ContextHop` & CSS-only Shadow DOM invariant:** `ContextHop(type: "iframe" | "shadow", locator: str, strategy: "css" | "xpath")` and `validate_context_chain_locators()` reject any XPath on `shadow` hops, shadow-hosted `iframe` hops, or targets inside Shadow DOM. `LocatorEngine.build_css_locator()` constructs CSS selectors across tiers 1–7.
- **Multi-context discovery & MCP `frame` tool:** `dom_distiller.js` traverses open `shadowRoot` hosts and same-origin `contentDocument` iframes up to depth `6`, enriches ARIA details (`getAccessibilityDetails()`), detects `closed_shadow_hosts`, `cross_origin_iframes`, and `virtualized_containers`, and provides `readVirtualizedRows()`. `SeleniumMCPClient` discovers `frame` (`switch`/`default`), switches into reachable top/parent cross-origin iframes (skipping `inside_shadow` frames), reads `accessibility://current` with `js_fallback`, and wraps `revalidate_in_context()`, `click_in_context()`, `fill_in_context()`, `select_in_context()`, and `read_element_in_context()` in `_run_in_context()` with guarded `finally: switch_to_default_content()`.
- **Bounded virtualized discovery & honest matrix:** `discover_virtualized_rows()` enforces `max_rendered_rows`, `max_scroll_iterations`, `max_duration_seconds`, stagnation, and bottom stops, setting `identity_mode="stable_id"` only when all rows have `aria-rowindex`/`data-row-index`/`data-row-id`/`data-key` and otherwise downgrading to `heuristic_text` (`identity_reliable=False`). `BrowserCapabilityMatrix.evaluate()` reports all 8 capabilities honestly without marking mocked features `supported`.
- **Context-aware compilation & backward compatibility:** `IRBuilder` deduplicates selectors using `(owner, type, value, context_chain)` keys. `page_object.j2` and `component.j2` emit `_enter_context()`, `_with_context()`, and `_find_in_root()` with `finally: self.driver.switch_to.default_content()`, while keeping flat-locator execution paths untouched. Legacy JSON logs/IRs without `context_chain` deserialize cleanly (`context_chain == []`).

### Slice 4 — gated read-only visual fallback and fail-closed PII redactor (`0227508`)

Slice 4 implements Workstream 2 Layer 4 across [pii_redactor.py](../src/browser/pii_redactor.py), [vision_client.py](../src/orchestration/vision_client.py), [dom_distiller.js](../src/browser/dom_distiller.js), [mcp_client.py](../src/browser/mcp_client.py), [action_log.py](../src/models/action_log.py), [action_logger.py](../src/execution/action_logger.py), and [orchestrator.py](../src/orchestration/orchestrator.py):

- **Pure-Python fail-closed PNG PII redactor:** `PIIScreenshotRedactor` decodes PNG chunks (`IHDR`, `IDAT`, `IEND`), verifies chunk CRCs, reconstructs scanline filters (`0`–`4` including Paeth) for non-interlaced 8-bit color types `0, 2, 4, 6`, verifies screenshot dimensions against viewport CSS dimensions × `dpr` (with `1.0` fallback), clamps regions to viewport coordinates with configurable padding, matches `SecretRedactor._secrets` against `text_candidates` locally, masks pixels deterministically, and strips all ancillary metadata chunks (`tEXt`, `zTXt`, `iTXt`, `eXIf`). Any `uninspectable_regions`, missing viewport/DPR mismatch, or unsupported PNG format raises `PIIRedactionBlockedError`.
- **Local sensitive-region extraction & in-memory capture:** `dom_distiller.js` adds `collectVisualControls()` and `extractSensitiveRegions()` covering notifications/toasts/alerts, password/secret/financial/PII inputs and table cells, regex PII text scans, closed shadow hosts, cross-origin iframes, and high-z-index opaque overlays—without ever receiving raw secrets from Python. `SeleniumMCPClient.capture_in_memory_screenshot_bytes()` calls `take_screenshot(output_path=None)` and fails closed if any disk path is returned.
- **Isolated read-only vision helper & audit telemetry:** `OpenAICompatibleVisionClient` validates output against `VisualFallbackHint` (rejecting `<html`, `//@`, `normalize-space(`, `${`, `{{`, or extra fields) and redacts secrets on HTTP/URL errors. `Orchestrator` triggers Layer 4 only within `max_visual_fallbacks = 2`, neutralizes spoofed prompt delimiters, preserves `_pinned_model`, logs frozen `VisualRedactionRecord` entries (`redacted_and_sent`, `blocked_fail_closed`, `budget_exhausted`), and escalates to `NEED_HUMAN` on fail-closed blocks.
- **Backward compatibility:** `vision_client=None` disables Layer 4 completely; legacy logs without `visual_*` fields deserialize with zero invocations and empty lists; `TokenTelemetry` remains 4 integer fields.

**Milestone test progression:** Baseline on `main` (`56e4a72b`) was **187 passed**; across Slices 1–4 (`0227508`), unit + E2E non-integration coverage reached **246 passed, 2 deselected** (`pytest -m "not integration" -v`); after Workstream 4 (`c8b8980` / `9242e0f`), merge verification reached **258 passed** (user-reported locally across unit, E2E, [test_benchmark_harness.py](../tests/unit/test_benchmark_harness.py), and Stage A live fixtures [test_stage_a_live_fixtures.py](../tests/benchmark/test_stage_a_live_fixtures.py)).

## 5. Repository implementation inventory

### Configuration and CLI

- [config/settings.py](../config/settings.py) *(unchanged in 4.0a)*
- [config/locator_rules.json](../config/locator_rules.json) *(unchanged in 4.0a)*
- [AGENTS.md](../AGENTS.md) *(added in 4.0a baseline commit `9a276eb`)*
- [docs/ai_qa_agent_v4_1_implementation_plan.md](./ai_qa_agent_v4_1_implementation_plan.md) *(added in 4.0a baseline commit `9a276eb`)*
- [main.py](../main.py)
- [pytest.ini](../pytest.ini)
- Workflow examples: [local_portal_workflow.json](../examples/local_portal_workflow.json), [pending_orders_workflow.json](../examples/pending_orders_workflow.json), [saucedemo_workflow.json](../examples/saucedemo_workflow.json), [pta_multipage_workflow.json](../examples/pta_multipage_workflow.json), [demowebshop_workflow.json](../examples/demowebshop_workflow.json), [demowebshop_slr_camera_workflow.json](../examples/demowebshop_slr_camera_workflow.json)

### Source modules

- **Models:** [workflow.py](../src/models/workflow.py), [llm_contract.py](../src/models/llm_contract.py), [action_log.py](../src/models/action_log.py), [ir.py](../src/models/ir.py)
- **Browser:** [dom_distiller.js](../src/browser/dom_distiller.js), [locator_engine.py](../src/browser/locator_engine.py), [snapshot_manager.py](../src/browser/snapshot_manager.py), [mcp_client.py](../src/browser/mcp_client.py), [capability_matrix.py](../src/browser/capability_matrix.py) *(new, Slice 3)*, [pii_redactor.py](../src/browser/pii_redactor.py) *(new, Slice 4)*
- **Execution:** [policy_engine.py](../src/execution/policy_engine.py), [verifier.py](../src/execution/verifier.py), [retry_manager.py](../src/execution/retry_manager.py), [completion_gate.py](../src/execution/completion_gate.py), [action_logger.py](../src/execution/action_logger.py)
- **Orchestration:** [history_manager.py](../src/orchestration/history_manager.py) *(new, Slice 1)*, [llm_client.py](../src/orchestration/llm_client.py), [orchestrator.py](../src/orchestration/orchestrator.py), [vision_client.py](../src/orchestration/vision_client.py) *(new, Slice 4)*
- **Compiler:** [ir_builder.py](../src/compiler/ir_builder.py), [compiler.py](../src/compiler/compiler.py), [validator.py](../src/compiler/validator.py)
- **Workbench:** [app.py](../src/web/app.py), [service.py](../src/web/service.py), [schemas.py](../src/web/schemas.py), [static UI](../src/web/static/)
- **Templates:** [page_object.j2](../templates/page_object.j2), [component.j2](../templates/component.j2), [test_script.j2](../templates/test_script.j2), [conftest.j2](../templates/conftest.j2)

### Tests and fixtures

- Unit tests: [test_models.py](../tests/unit/test_models.py), [test_browser_intelligence.py](../tests/unit/test_browser_intelligence.py), [test_mcp_client.py](../tests/unit/test_mcp_client.py), [test_llm_client.py](../tests/unit/test_llm_client.py), [test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py), [test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py), [test_web_workbench.py](../tests/unit/test_web_workbench.py), [test_pii_redactor.py](../tests/unit/test_pii_redactor.py) *(new, Slice 4)*, [test_vision_client.py](../tests/unit/test_vision_client.py) *(new, Slice 4)*, [test_benchmark_harness.py](../tests/unit/test_benchmark_harness.py) *(new, Workstream 4)*
- Benchmark harness & Stage A live suite *(new, Workstream 4)*: [models.py](../tests/benchmark/models.py), [scenarios.py](../tests/benchmark/scenarios.py), [fixtures_server.py](../tests/benchmark/fixtures_server.py), [zero_token_audit.py](../tests/benchmark/zero_token_audit.py), [evaluator.py](../tests/benchmark/evaluator.py), [runner.py](../tests/benchmark/runner.py), [test_stage_a_live_fixtures.py](../tests/benchmark/test_stage_a_live_fixtures.py)
- Live MCP integration: [test_mcp_live.py](../tests/integration/test_mcp_live.py)
- E2E: [test_compiler_e2e.py](../tests/e2e/test_compiler_e2e.py), [test_full_workflow_e2e.py](../tests/e2e/test_full_workflow_e2e.py)
- Fixture: [mock_portal_server.py](../tests/fixtures/mock_portal_server.py)

## 6. Dependency and environment record

Verified via `git diff 56e4a72b..02275086 -- requirements.txt`, [requirements.txt](../requirements.txt) was **not modified** across Slices 1–4 (zero new external Python or Node dependencies):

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

The MCP server remains pinned in [config/settings.py](../config/settings.py) to `@angiejones/mcp-selenium@0.2.3`. Local PNG decoding, scanline filter reconstruction, pixel masking, and metadata-stripped re-encoding in [pii_redactor.py](../src/browser/pii_redactor.py) use Python standard library modules (`struct`, `zlib`, `math`) without adding Pillow or OpenCV.

## 7. Verification record

User-reported local verification commands and results for Milestone 4.0a (`0227508` Slices 1–4 and `9242e0f` merge including Workstream 4):

| Command | Result | Scope & Attribution |
|---|---:|---|
| Milestone 4.0a merge suite (`9242e0f`) + Stage A live fixtures | 258 passed | User-reported local merge verification including Workstream 4 `test_benchmark_harness.py`, `6/6` Stage A live Chrome scenarios (`STAGE_A_01`–`STAGE_A_06`), and `verified_zero_token=True` subprocess replay |
| `.venv\Scripts\python.exe -m pytest -m "not integration" -v` (`0227508`) | 246 passed, 2 deselected | User-reported local non-integration run at `0227508` (`2` live MCP integration tests deselected) |
| `node --check src\browser\dom_distiller.js` | Passed | User-reported JS syntax check (also covered in unit suite by `test_dom_distiller_javascript_syntax`) |
| `git diff --check` | Passed | Clean diff hygiene verified locally |

### `BrowserCapabilityMatrix` truthfulness table

Default evaluation (`live_*_verified=False`, `visual_redaction_configured=True`) vs. post-Stage-A live Chrome evaluation (user-reported at `9242e0f`) from [src/browser/capability_matrix.py](../src/browser/capability_matrix.py):

| Capability | Default → Post-Stage-A status | Implemented runtime vs. compiled support | Verification basis | Explicit architectural limits |
|---|---|---|---|---|
| `open_shadow_dom` | `partially_supported` → **`supported`** *(Stage A live verified)* | **Runtime:** `buildCssLocator` + recursive `shadowRoot` traversal; MCP `resolveInContext` JS hops.<br>**Compiled:** `host.shadow_root.find_element(By.CSS_SELECTOR, ...)` | Mocked adapter unit tests + **Stage A live Chrome (`STAGE_A_01`) & 0-token subprocess replay** | **CSS-only** inside Shadow DOM; XPath is rejected by `ContextHop` and `validate_context_chain_locators()` |
| `closed_shadow_dom` | `unsupported` → **`unsupported`** *(always `unsupported`)* | **Runtime:** Heuristic detection of visible empty custom-element hosts lacking `.shadowRoot` in `closed_shadow_hosts`.<br>**Compiled:** None | Unit tests + **Stage A live Chrome (`STAGE_A_02`, `closed_shadow_detected=True`)** without fabricated locators | Inaccessible to W3C WebDriver/DOM `shadowRoot` APIs; never fabricates locators; blocks Layer 4 screenshots |
| `same_origin_iframe` | `partially_supported` → **`supported`** *(Stage A live verified)* | **Runtime:** `dom_distiller.js` `contentDocument` traversal; MCP `frame` tool with `finally: switch_to_default_content()`.<br>**Compiled:** `EC.frame_to_be_available_and_switch_to_it` + `finally: default_content()` | Mocked MCP `frame` tests + **Stage A live Chrome (`STAGE_A_01`) & 0-token replay** | Context recursion depth capped at `6` hops in `dom_distiller.js` |
| `cross_origin_iframe` | `partially_supported` → **`partially_supported`** *(policy cap; live verified)* | **Runtime:** `extract_dom_snapshot()` switches driver frames for up to 5 top/parent-reachable frames and resets `default_content()`.<br>**Compiled:** `switch_to.frame` + `default_content()` cleanup | Mocked MCP `frame` tests + **Stage A two-port live Chrome (`STAGE_A_03`) & 0-token replay** | Subject to browser cross-origin restrictions; shadow-hosted cross-origin iframes are skipped at MCP runtime; blocks Layer 4 screenshots |
| `nested_iframe_shadow_dom` | `partially_supported` → **`supported`** *(Stage A live verified)* | **Runtime:** Typed `ContextHop` splitting (`_split_iframe_prefix` + JS `resolveInContext`).<br>**Compiled:** `_enter_context()` / `_with_context()` tracking `current_root` & `in_shadow` | Unit tests + **Stage A live Chrome (`STAGE_A_01`: `iframe->shadow` & `shadow->iframe`) & 0-token replay** | Shadow-hosted `iframe` hops require `strategy="css"`; inner cross-origin iframes stop JS traversal with explicit error |
| `accessibility_inspection` | `partially_supported` → **`supported`** *(Stage A live verified via `js_fallback`)* | **Runtime:** `read_accessibility_tree()` reads `accessibility://current` when advertised; otherwise `js_fallback` (`getRole`, `getLabel`, `getAccessibilityDetails`).<br>**Compiled:** Discovery-time only | Mocked MCP + JS fallback tests + **Stage A live Chrome (`STAGE_A_05` ARIA widgets & modal scoping)** | Depends on MCP server exposing `accessibility://current`; otherwise relies on DOM/ARIA JS fallback |
| `virtualized_tables` | `partially_supported` → **`partially_supported`** *(policy cap; live verified)* | **Runtime:** `detectVirtualizedContainers()` + bounded `discover_virtualized_rows()` (`max_rendered_rows`, `max_scroll_iterations`, `max_duration_seconds`, stagnation/bottom stop).<br>**Compiled:** None | Mocked `execute_script` tests + **Stage A live Chrome (`STAGE_A_04`: `stable_id` vs `heuristic_text`)** | Top-level `document.querySelector` only; off-screen rows require scrolling; falls back to `heuristic_text` (`identity_reliable=False`) when stable row IDs are absent |
| `canvas_controls` | `partially_supported` → **`partially_supported`** *(honestly unpromoted after Stage A fail-closed screenshot)* | **Runtime:** `collectVisualControls()` + gated Layer 4 `PIIScreenshotRedactor` + read-only `OpenAICompatibleVisionClient`.<br>**Compiled:** Advisory hint only; requires resolvable DOM/context target | Unit tests + **Stage A live Chrome (`STAGE_A_06`)**: `collectVisualControls()` & `extractSensitiveRegions()` succeeded, while `capture_in_memory_screenshot_bytes()` failed closed on `@angiejones/mcp-selenium@0.2.3` | Fails closed to `NEED_HUMAN` on uninspectable surfaces, missing capture/extractor, DPR mismatch, or PNG format violation; cannot infer unsemantic pixel PII |

### What is verified vs. not yet verified

- **Verified by mocked unit & E2E tests:** Pydantic contracts, orchestrator turn/batch/reconciliation/approval/Layer-4 loops, `OpenAICompatibleLLMClient` & `OpenAICompatibleVisionClient` HTTP handling/redaction, `PIIScreenshotRedactor` PNG decode/mask/re-encode/fail-closed guards, `SeleniumMCPClient` context & virtualization orchestration, `IRBuilder`/`Compiler`/`Validator` Stage 1 & 2 rules + stubbed WebDriver execution, `WorkbenchService` async approval/replay/egress/process-tree cleanup, and `test_benchmark_harness.py` Stage B scorecard/audit logic.
- **Verified in Stage A live headless Chrome (`9242e0f`, user-reported `6/6` scenarios):** Real Chrome + MCP execution of open/closed Shadow DOM, `iframe->shadow` and `shadow->iframe` chains, two-port cross-origin iframe switching + `default_content()` cleanup + skipping `inside_shadow` cross-origin iframes, bounded virtualized scrolling (`stable_id` vs `heuristic_text`), ARIA widgets + visible modal scoping, `<canvas>`/`extractSensitiveRegions()`, and `verified_zero_token=True` compiled replay subprocesses. Also confirmed empirically that `@angiejones/mcp-selenium@0.2.3` `take_screenshot` triggers fail-closed `PIIRedactionBlockedError`, keeping `live_canvas_visual_verified=False`.
- **Verified by static checks & inspection:** `dom_distiller.js` syntax (`node --check`), clean `git diff --check`, and untouched `config/settings.py`, `config/locator_rules.json`, and `requirements.txt`.
- **Not yet verified in live runtime:** Live multimodal vision endpoint calls via `OpenAICompatibleVisionClient` + live Layer 4 `PIIScreenshotRedactor` execution with a screenshot provider supporting `output_path=None`, and live interactive **Stage B** LLM discovery vs. 0-token replay benchmark runs (`runner.py`).

## 8. Deviations, limitations, and follow-up

### Deliberate non-breaking interface additions

- `TokenTelemetry` remains strictly 4 integer fields (`input_tokens`, `output_tokens`, `llm_calls`, `retry_tokens`); vision token usage is returned on `VisionResult` without altering `TokenTelemetry` schema compatibility.
- `VerifiedActionStep.context_chain`, `AssertionRecord.context_chain`, `IRStep.context_chain`, `IRAssertion.context_chain`, `IRLocator.context_chain`, `WorkflowInput.allowed_mutations`, `WorkflowExecutionLog.model_transitions`, `WorkflowExecutionLog.approvals`, and `WorkflowExecutionLog.visual_*` all provide backward-compatible defaults so pre-4.0a serialized logs, IR JSONs, and workflow inputs continue to deserialize cleanly.
- `Orchestrator.__init__()` preserves defaults (`vision_client=None`, `approval_callback=None`, `history_manager=None`) so existing callers require no signature updates.

### Architectural, privacy, and operational limitations

- **Cross-origin iframe inside Shadow DOM:** Supported in compiled Python Selenium templates (`_enter_context()`), but intentionally unsupported at MCP runtime (`extract_dom_snapshot()` skips `inside_shadow=True`; `resolveInContext()` fails closed) due to MCP `frame` locator constraints.
- **Closed Shadow DOM:** Heuristic detection only (`closed_shadow_hosts`); traversal is impossible under W3C WebDriver/DOM boundaries and always escalates to `NEED_HUMAN` while blocking Layer 4 screenshots.
- **Virtualized tables:** Top-level document containers only; tables without `aria-rowindex`/`data-row-index`/`data-row-id`/`data-key` downgrade to `identity_mode="heuristic_text"` (`identity_reliable=False`), which is unreliable for identical rows under DOM recycling.
- **Layer 4 PNG & MCP boundaries:** `PIIScreenshotRedactor` supports non-interlaced 8-bit PNG color types `0, 2, 4, 6` and fails closed on palette/16-bit/interlaced PNGs, DPR mismatches, or uninspectable surfaces. `capture_in_memory_screenshot_bytes()` rejects disk paths returned by MCP, but cannot inspect or control internal temp-file handling inside an external third-party MCP server process. Pure pixel PII inside `<canvas>` lacking DOM semantics/text cannot be inferred locally.
- **Duplicate-mutation boundary:** Reconciliation fails closed to `UNKNOWN` -> `NEED_HUMAN` on ambiguous submit timeouts and never guesses idempotency; absolute zero backend duplicates cannot be guaranteed client-side if an external backend exposes neither idempotency keys nor observable state.

## 9. Team handoff

Recommended review sequence:

1. Read [ai_qa_agent_v4_1_implementation_plan.md](./ai_qa_agent_v4_1_implementation_plan.md) alongside this report and [AGENTS.md](../AGENTS.md).
2. Review security and reliability boundaries first: [policy_engine.py](../src/execution/policy_engine.py), [validator.py](../src/compiler/validator.py), [verifier.py](../src/execution/verifier.py), [retry_manager.py](../src/execution/retry_manager.py), and [pii_redactor.py](../src/browser/pii_redactor.py).
3. Review multi-layer browser traversal and compilation: [dom_distiller.js](../src/browser/dom_distiller.js), [mcp_client.py](../src/browser/mcp_client.py), [capability_matrix.py](../src/browser/capability_matrix.py), [page_object.j2](../templates/page_object.j2), and [component.j2](../templates/component.j2).
4. Milestone 4.0a Stage A Gate Sign-Off merged to `main` (`9242e0f`). Milestone 4.0b Slices 1–2 are now implemented on `feat/v4-0b-java-repo-integration`; see [milestone_4_0b_progress_report.md](./milestone_4_0b_progress_report.md) and [implementation_report_milestone_4_0b_slices_1_to_2.md](./implementation_report_milestone_4_0b_slices_1_to_2.md) for Milestone 4.0b progress and technical details.
