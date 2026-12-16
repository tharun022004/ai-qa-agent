# Milestone 4.0a Progress & Technical Status Report (Slices 1–4)

### 1. Executive Snapshot & Verified Git Metadata

- **Repository Branch / Merge Commit:** Milestone 4.0a merged to `main` at `9242e0f` (`merge: Milestone 4.0a core hardening, 4-layer browser intelligence, and two-stage benchmarks (258 passed)`)
- **Workstream 4 Commit SHA:** `c8b8980` (`feat(4.0a): workstream 4 two-stage benchmark harness, Stage A live fixtures, and zero-token replay audit`)
- **Verified Code Baseline Commit SHA (Slices 1–4):** `02275086ed826e0084b6155525cdc345d9b06557`
- **Merge-Base with pre-4.0a `main`:** `56e4a72b3eb806091d6d508d9126e2a3154f4a85`
- **Commit History (`56e4a72b..9242e0f`):**
  - `9242e0f` — `merge: Milestone 4.0a core hardening, 4-layer browser intelligence, and two-stage benchmarks (258 passed)`
  - `c8b8980` — `feat(4.0a): workstream 4 two-stage benchmark harness, Stage A live fixtures, and zero-token replay audit`
  - `da1e5cf` — `docs(4.0a): add Milestone 4.0a (Slices 1-4) implementation report`
  - `06c6543` — `docs(4.0a): add Milestone 4.0a Slices 1-4 progress and technical status report`
  - `0227508` — `feat(4.0a): slice 4 gated read-only visual fallback, fail-closed PII redactor, and audit hardening`
  - `5e2dfa1` — `feat(4.0a): slice 3 multi-layer browser intelligence, ContextHop, capability matrix, and audit hardening`
  - `ad18b54` — `feat(4.0a): slice 2 security hardening, 5-tier auth matrix, approval gate, and 3-stage isolation`
  - `06675a6` — `feat(4.0a): slice 1 orchestration hardening and 3-state reconciliation`
  - `9a276eb` — `docs: add AGENTS.md and v4.1 plan pinned to baseline 56e4a72`

- **Scope Status:**
  - **Completed (Milestone 4.0a, Slices 1–4 + Workstream 4 Stage A):**
    - Slice 1: Workstream 1 (Deterministic Orchestration, Pinned-Model Fallback, Fill-Batch Eligibility, Modal-Scoped Snapshots, Structured Action Ledger, 3-State Business Reconciliation).
    - Slice 2: Workstream 3 (5-Tier Authorization Matrix, Indirect Prompt-Injection Defense, 6-Step Human Approval Gate, 3-Stage Security Boundary & Egress/Container Isolation).
    - Slice 3: Workstream 2 Layers 1–3 (DOM + Accessibility + `ContextHop` Traversal, CSS-only Shadow DOM, Bounded Virtualized Tables, `BrowserCapabilityMatrix`, Compiler `ContextHop` Generation).
    - Slice 4: Workstream 2 Layer 4 (Gated Read-Only Visual Fallback, Local Fail-Closed Pure-Python PNG PII Redactor, Visual Audit Telemetry).
    - Workstream 4 (`c8b8980` / `9242e0f`): Two-Stage Benchmark Harness (`tests/benchmark/`), `StageAFixtureCluster` two-origin HTTP fixture suite, `ZeroTokenReplayAuditor` + subprocess zero-token audit plugin, and Stage A live headless Chrome + MCP verification (`6/6` Stage A scenarios passed per user-reported local live run).
  - **Pending Stage B Execution:** Live LLM Discovery vs. 0-Token Replay runs against an interactive LLM endpoint (`tests/benchmark/runner.py`, `STAGE_B_SCENARIOS`).
  - **Active Next Milestone (Milestone 4.0b — In Progress on `feat/v4-0b-java-repo-integration`):** Incremental `tree-sitter-java` + SQLite FTS5 repository indexer (`repo_index.sqlite`), Verified Flow Registry (`config/flow_registry.json`), evidence-based locator deduplication, native Java Selenium compiler backend (`templates/java/`), and parser-aware `.patch` export.
- **Dependency & Protected-File Status:**
  - Verified via `git diff 56e4a72b..9242e0f -- config/settings.py config/locator_rules.json requirements.txt`: **empty diff (completely untouched)** throughout all of Milestone 4.0a. Zero new external Python or Node dependencies were added in 4.0a; all PNG parsing/redaction, multi-port benchmark HTTP servers, and zero-token/container controls use Python standard library modules (`struct`, `zlib`, `math`, `ipaddress`, `hashlib`, `http.server`, `urllib`).
- **Milestone 4.0a Completion Verification Status (User-Reported at Merge Commit `9242e0f`):**
  - Full Milestone 4.0a regression & Stage A live suite: **`258 passed`** recorded on merge commit `9242e0f` (user-reported local run including Stage A live fixtures and `test_benchmark_harness.py` unit tests).
  - Slices 1–4 pre-merge unit/E2E baseline (`0227508`, `pytest -m "not integration" -v`): **`246 passed, 2 deselected`** *(user-reported)*.
  - JavaScript syntax (`node --check src\browser\dom_distiller.js`): **clean** *(user-reported)*.
  - Diff hygiene (`git diff --check`): **clean** *(user-reported)*.

---

### 2. High-Level Architecture Overview (Current State)

- **Orchestration & Reliability:**
  - [Orchestrator](../src/orchestration/orchestrator.py) executes a bounded turn loop (`max_turns = 20`) where the LLM proposes strictly typed JSON actions ([LLMResponse](../src/models/llm_contract.py#L126-L164)) capped at **at most one `click` or `select` per turn**, while multi-field `fill` batches run only when `_check_fill_batch_eligibility()` verifies a shared `form*` scope, contiguous non-interleaved placement, unique targets/locators, and no dependency/navigation flags (auto-splitting on failure or mid-batch DOM mutation).
  - [OpenAICompatibleLLMClient](../src/orchestration/llm_client.py#L32-L305) pins `pinned_model` with `temperature: 0`, honors bounded `Retry-After` waits on HTTP `429`, retries transient `502`/`503`/`504`/network errors, and transitions only along an ordered fallback pool while recording `ModelTransitionRecord` entries and carrying forward [HistoryManager](../src/orchestration/history_manager.py#L44-L143)'s sliding turn summaries and structured `ACTION_LEDGER`.
  - When a state-changing action ends in `dispatched_outcome_unknown`, [Verifier](../src/execution/verifier.py#L132-L273) reconciles against a 5-priority signal hierarchy into `CONFIRMED_COMPLETED`, `CONFIRMED_NOT_EXECUTED`, or `UNKNOWN`, and [RetryManager](../src/execution/retry_manager.py#L112-L186) authorizes automatic retry **only** for non-destructive `CONFIRMED_NOT_EXECUTED` actions when `idempotent_permitted=True` (escalating `UNKNOWN` to `NEED_HUMAN`).

- **Security & Governance:**
  - [PolicyEngine](../src/execution/policy_engine.py#L102-L599) enforces a 5-tier Authorization Matrix (`read_only`, `reversible_ui`, `ordinary_state_changing`, `sensitive_state_changing`, `destructive_irreversible`) evaluated against command, semantic labels, context container/modal/URL, and typed `WorkflowInput.allowed_mutations` ([AllowedMutation](../src/models/workflow.py#L11-L24)).
  - Prompt framing isolates untrusted page elements inside `<<<UNTRUSTED_PAGE_ELEMENTS_START>>>...<<<UNTRUSTED_PAGE_ELEMENTS_END>>>` and visual hints inside `<<<UNTRUSTED_VISUAL_HINT_START>>>...<<<UNTRUSTED_VISUAL_HINT_END>>>` (neutralizing spoofed markers) alongside `TRUSTED_WORKFLOW_SCOPE`.
  - Actions requiring approval enter a deterministic 6-step pause-and-verify gate using SHA-256 `action_hash`, human-only `approver_id` validation (`_DISALLOWED_APPROVER_IDS` and `llm:`/`agent:`/`model:`/`assistant:`/`system:` prefix checks), frozen `ApprovalRecord` persistence, and mismatch rejection.
  - [Validator](../src/compiler/validator.py#L235-L318) explicitly marks Stage 1 AST/import/`pytest --collect-only` validation as `trusted_for_execution=False`; Stage 2 execution applies `build_egress_rules()` (`MAP * ~NOTFOUND` + PAC proxy blocking RFC1918/link-local/metadata IPs), restricted non-root Docker execution via `ContainerReplayRunner`, or explicit `developer_confirmed=True` gating for local headed Chrome in [WorkbenchService](../src/web/service.py#L884-L1075).

- **Four-Layer Browser Intelligence:**
  - **Layer 1 (DOM):** [dom_distiller.js](../src/browser/dom_distiller.js) and [SnapshotManager](../src/browser/snapshot_manager.py) extract compact XPath-free `ID|tag|label|[state]` rows (90-row default, 150-row retry budget) with visible-modal scoping (`MODAL_SCOPE: active_dialog_only`) and landmark omission summaries.
  - **Layer 2 (Accessibility):** Extracts roles, accessible names, `aria-expanded`, `aria-controls`, `aria-activedescendant`, and `aria-haspopup` via `accessibility://current` MCP resource when exposed, with deterministic JS fallback (`js_fallback`).
  - **Layer 3 (Context & Virtualization):** Models nested contexts via typed `ContextHop` chains (`iframe` | `shadow`), enforces **CSS-only** selectors inside Shadow DOM (`validate_context_chain_locators()`), switches driver frames for reachable cross-origin iframes with guaranteed `finally` `default_content()` reset, flags closed Shadow DOM hosts, and supports bounded virtualized table scrolling (`discover_virtualized_rows()`).
  - **Layer 4 (Visual Fallback):** Triggered deterministically on target resolution failure, `<canvas>`/image controls, closed shadow/unresolvable widgets, or repeated failures (`>= 2`); captures in-memory PNG bytes without disk paths, extracts local sensitive DOM/PII/notification/overlay regions via `extractSensitiveRegions()`, masks them locally via [PIIScreenshotRedactor](../src/browser/pii_redactor.py#L174-L341) (failing closed on uninspectable surfaces or DPR/format mismatches), and queries a separate read-only [VisionClient](../src/orchestration/vision_client.py#L60-L175) without mutating the pinned planner model.

- **Zero-Token Compiler & Workbench:**
  - [IRBuilder](../src/compiler/ir_builder.py), [Compiler](../src/compiler/compiler.py), [page_object.j2](../templates/page_object.j2), and [component.j2](../templates/component.j2) deterministically compile verified `WorkflowExecutionLog` records into Python Selenium Page Objects and `SharedUiComponent` classes supporting `_enter_context()` / `_with_context()` traversal and `finally: driver.switch_to.default_content()` cleanup.
  - [WorkbenchService](../src/web/service.py) and [app.py](../src/web/app.py) expose async human approval endpoints (`GET`/`POST /api/runs/{run_id}/approval`), SSE approval events, in-memory secret isolation, and 0-token pytest replay.

---

### 3. Detailed Breakdown by Completed Slice (Slices 1–4)

#### Slice 1 — Orchestration Hardening & 3-State Business Reconciliation (`06675a6`)
- **Objective & Plan Alignment:** Satisfies **Milestone 4.0a Workstream 1** (eliminating mid-run drift, stale-DOM aborts, duplicate business mutations on unknown submit outcomes, and ungraceful provider rate-limit/outage failures).
- **Key Modules, Classes & Functions Added/Modified:**
  - [src/orchestration/llm_client.py](../src/orchestration/llm_client.py): `OpenAICompatibleLLMClient` (`pinned_model`, `active_model`, `fallback_models`, `max_retry_after_seconds`, `_retry_after_seconds`, `model_transitions`), `LLMResult.model` & `LLMResult.transitions`.
  - [src/orchestration/history_manager.py](../src/orchestration/history_manager.py) *(new)*: `ActionLedgerEntry`, `HistoryManager` (`record_action`, `record_turn`, `format_prompt_history`).
  - [src/models/llm_contract.py](../src/models/llm_contract.py): `LLMResponse.validate_single_state_changing_action()`.
  - [src/models/action_log.py](../src/models/action_log.py): `ModelTransitionRecord`, `VerifiedActionStep.reconciliation_outcome`, `WorkflowExecutionLog.model_transitions`.
  - [src/browser/dom_distiller.js](../src/browser/dom_distiller.js) & [src/browser/snapshot_manager.py](../src/browser/snapshot_manager.py): `isVisibleModalContainer()`, `getActiveModalRoots()`, `getStateFlags()`, `DEFAULT_LLM_ELEMENT_ROWS = 90`, `RETRY_LLM_ELEMENT_ROWS = 150`, modal-scoped `format_llm_payload()`, omitted-landmark summary (`ELEMENTS_OMITTED`).
  - [src/execution/verifier.py](../src/execution/verifier.py): `ReconciliationOutcome`, `ReconciliationResult`, `Verifier.capture_reconciliation_baseline()`, `Verifier.reconcile_unknown_outcome()`.
  - [src/execution/retry_manager.py](../src/execution/retry_manager.py): `RetryManager.decide_reconciled()`.
  - [src/execution/policy_engine.py](../src/execution/policy_engine.py): `PolicyEngine.is_idempotent_retry_permitted()`.
  - [src/execution/action_logger.py](../src/execution/action_logger.py): `ActionLogger.record_model_transition()`.
  - [src/orchestration/orchestrator.py](../src/orchestration/orchestrator.py): `_check_fill_batch_eligibility()`, mid-batch DOM mutation split, single state-changing action refresh, 3-state reconciliation flow.
- **Core Mechanisms & Security/Reliability Invariants Enforced:**
  - `LLMResponse` enforces `<= 1` `click` or `select` per turn; `Orchestrator` additionally checks this and refreshes snapshots immediately if trailing actions exist after a state-changing action.
  - `_check_fill_batch_eligibility()` requires contiguous leading `fill` actions, unique element IDs/locators, single shared `form*` `context_container`, `match_count == 1`, and no `dependent_field`/`triggers_navigation`; any mid-batch `mutation_version` bump aborts remaining fills and trailing actions to replan cleanly.
  - HTTP `429` honors `Retry-After` capped by `max_retry_after_seconds` (default `60.0s`) before transitioning to `fallback_models` and pinning `active_model` to the responding fallback for subsequent turns.
  - 5-tier reconciliation priority: (1) new transaction/record ID (`data-transaction-id`/`data-record-id`/`data-order-id`/`data-tx-id` or `TXN|ORD|ORDER|INV|REF-*`), (2) optional read-only `state_probe`, (3) updated target record list (`tr`, `[role='row']`, etc.), (4) explicit completion vs. rejection/validation alerts, (5) `fill`/`select` live control value checks—never guessing success/non-execution for submit clicks on absent banners alone.
- **Backward Compatibility Preserved:**
  - `TokenTelemetry` retains its exact 4 integer fields (`input_tokens`, `output_tokens`, `llm_calls`, `retry_tokens`).
  - `VerifiedActionStep.reconciliation_outcome` defaults to `None`; `WorkflowExecutionLog.model_transitions` defaults to `[]`; legacy `Orchestrator` and `LLMClient` tuple/model return formats remain supported in `_propose()`.
- **Automated Test Coverage Added:**
  - [tests/unit/test_models.py](../tests/unit/test_models.py): `test_llm_response_rejects_multiple_state_changing_actions_per_turn`, `test_action_log_accepts_model_transitions_and_reconciliation_outcome`.
  - [tests/unit/test_llm_client.py](../tests/unit/test_llm_client.py): `test_session_pins_to_fallback_after_controlled_mid_run_transition`, `test_retry_after_wait_cap_prevents_excessive_sleep_and_triggers_fallback`, `test_retry_after_sleep_is_capped_at_max_retry_after_seconds`, `test_prompt_framing_isolates_untrusted_page_data`.
  - [tests/unit/test_browser_intelligence.py](../tests/unit/test_browser_intelligence.py): `test_snapshot_emits_non_default_state_flags_only`, `test_snapshot_scopes_to_visible_modal_and_falls_back_to_full_page_on_retry`.
  - [tests/unit/test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py): `test_controlled_fallback_records_model_transition_and_receives_ledger`, `test_fill_batch_auto_split_aborts_remaining_fills_and_trailing_click`, `test_verifier_reconciliation_priorities_and_submit_click_guardrail`, `test_retry_manager_decide_reconciled_policies`, `test_orchestrator_reconciles_confirmed_completed_and_retries_confirmed_not_executed`, `test_orchestrator_submit_timeout_with_intact_form_fails_closed_to_need_human`.

#### Slice 2 — Security Hardening, 5-Tier Auth Matrix, Approval Gate & 3-Stage Isolation (`ad18b54`)
- **Objective & Plan Alignment:** Satisfies **Milestone 4.0a Workstream 3** (defending against indirect prompt injection, enforcing typed workflow mutation scopes, auditable human approval gates, and separating static validation from isolated replay).
- **Key Modules, Classes & Functions Added/Modified:**
  - [src/models/workflow.py](../src/models/workflow.py): `AllowedMutation`, `WorkflowInput.allowed_mutations`.
  - [src/models/action_log.py](../src/models/action_log.py): frozen `ApprovalRecord`, `WorkflowExecutionLog.approvals`.
  - [src/execution/policy_engine.py](../src/execution/policy_engine.py): `AuthorizationTier`, `AuthorizationDecision`, `PolicyEngine.evaluate_authorization()`, `compute_action_hash()`, `is_valid_human_approver()`, `verify_approval_record()`.
  - [src/execution/action_logger.py](../src/execution/action_logger.py): `ActionLogger.record_approval()`.
  - [src/orchestration/orchestrator.py](../src/orchestration/orchestrator.py): `TRUSTED_WORKFLOW_SCOPE` framing, pre-dispatch authorization check, 6-step `approval_callback` pause/verify flow.
  - [src/orchestration/llm_client.py](../src/orchestration/llm_client.py): explicit security framing rule in system message.
  - [src/compiler/validator.py](../src/compiler/validator.py): `ValidationReport(stage="static_validation", trusted_for_execution=False)`, `BrowserEgressPolicy`, `build_egress_rules()`, `ContainerReplayConfig`, `ContainerReplayRunner`.
  - [templates/conftest.j2](../templates/conftest.j2): `AI_QA_HOST_RESOLVER_RULES` and `AI_QA_PROXY_PAC_URL` Chrome options wiring.
  - [src/web/schemas.py](../src/web/schemas.py), [src/web/app.py](../src/web/app.py), [src/web/service.py](../src/web/service.py), [src/web/static/index.html](../src/web/static/index.html), [src/web/static/app.js](../src/web/static/app.js): `ApprovalDecisionRequest`, `ReplayRequest(execution_mode, developer_confirmed)`, `/api/runs/{run_id}/approval`, container/local egress enforcement, and Workbench UI approval panel + headed replay confirmation checkbox.
- **Core Mechanisms & Security/Reliability Invariants Enforced:**
  - Ambiguous labels (`"Confirm"`, `"Proceed"`, `"Save"`) escalate to `destructive_irreversible` or `sensitive_state_changing` when surrounding `context_container`, `item_context`, `page_url`, or modal state indicates destructive/sensitive context.
  - When `allowed_mutations` is populated, state-changing and destructive actions outside the typed `operation`/`resource_type`/`permitted_scope` are blocked (`allowed=False`) with `NEED_HUMAN`; `destructive_irreversible` **always** requires human approval even when matched.
  - `verify_approval_record()` rejects mismatched `run_id`/`action_hash`, `rejected` decisions, and non-human approver IDs (`llm`, `agent`, `model`, `assistant`, `system`, `ai`, `bot`, `auto`, `self`, or `prefix:`/`-`/`_` variants).
  - Containerized replay fails closed when Docker is unavailable (`HTTP 503`), strips `OPENAI_API_KEY` and `DOCKER_HOST`, mounts the suite read-only (`/workspace:ro`), drops all capabilities (`--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--read-only`, `--user 65534:65534`, CPU/memory/PID caps), and injects browser egress rules blocking RFC1918/loopback/link-local/metadata endpoints (`169.254.169.254`, `metadata.google.internal`, `metadata.goog`, `169.254.170.2`). Local headed replay requires `developer_confirmed=True` (`HTTP 403` otherwise) and applies the same browser egress flags.
- **Backward Compatibility Preserved:**
  - `WorkflowInput.allowed_mutations` defaults to `[]` (legacy workflows retain goal-only ordinary state-changing behavior while `sensitive_state_changing` and `destructive_irreversible` still require approval).
  - `ApprovalRecord` defaults cleanly on `WorkflowExecutionLog.approvals=[]`.
  - `ReplayRequest` defaults `execution_mode="local"` and `developer_confirmed=False` (headless local replay still works out of the box without extra confirmation).
- **Automated Test Coverage Added:**
  - [tests/unit/test_models.py](../tests/unit/test_models.py): `test_allowed_mutation_schema_and_frozen_approval_record`.
  - [tests/unit/test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py): `test_five_tier_authorization_matrix_and_allowed_mutations_edge_cases`, `test_indirect_prompt_injection_cannot_escalate_scope_or_dispatch`, `test_six_step_human_approval_gate_approve_reject_and_tamper_checks`.
  - [tests/unit/test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py): `test_stage_one_static_validation_is_explicitly_untrusted_and_conftest_has_egress_hooks`, `test_stage_two_egress_rules_and_container_command_isolation`.
  - [tests/unit/test_web_workbench.py](../tests/unit/test_web_workbench.py): `test_headed_replay_requires_developer_confirmation_and_enforces_egress_rules`, `test_container_replay_fails_closed_without_docker_and_runs_isolated_when_available`, `test_workbench_async_approval_lifecycle_and_cancellation_cleanup`.

#### Slice 3 — Multi-Layer Browser Intelligence, `ContextHop` & Capability Matrix (`5e2dfa1`)
- **Objective & Plan Alignment:** Satisfies **Milestone 4.0a Workstream 2 (Layers 1–3)** and the Browser Discovery Capability Matrix acceptance criteria.
- **Key Modules, Classes & Functions Added/Modified:**
  - [src/models/ir.py](../src/models/ir.py): `ContextHop`, `validate_context_chain_locators()`, `context_chain` fields on `IRStep`, `IRAssertion`, `IRLocator`.
  - [src/models/action_log.py](../src/models/action_log.py): `context_chain` and validator hooks on `VerifiedActionStep` and `AssertionRecord`.
  - [src/browser/capability_matrix.py](../src/browser/capability_matrix.py) *(new)*: `CapabilityStatus`, `CapabilityEntry`, `BrowserCapabilityMatrix.evaluate()`.
  - [src/browser/locator_engine.py](../src/browser/locator_engine.py): `build_css_locator()`, `validate_context_chain()`, `context_valid`/`context_error` handling in `revalidate()`.
  - [src/browser/dom_distiller.js](../src/browser/dom_distiller.js): `buildCssLocator()`, `getAccessibilityDetails()`, `detectVirtualizedContainers()`, `readVirtualizedRows()`, recursive `collectFromRoot()` (depth cap 6) for open Shadow DOM + same-origin iframes, `closed_shadow_hosts`, `cross_origin_iframes`.
  - [src/browser/mcp_client.py](../src/browser/mcp_client.py): `DISCOVERED_TOOL_SCHEMAS["frame"]`, `switch_to_frame()`, `switch_to_default_content()`, `_run_in_context()`, `revalidate_in_context()`, `click_in_context()`, `fill_in_context()`, `select_in_context()`, `read_element_in_context()`, `read_accessibility_tree()`, `discover_virtualized_rows()`, cross-origin iframe extraction in `extract_dom_snapshot()`.
  - [src/browser/snapshot_manager.py](../src/browser/snapshot_manager.py): `in-shadow`/`in-iframe` state flags, context-aware deduplication and `find_matching_element_id()`.
  - [src/execution/verifier.py](../src/execution/verifier.py) & [src/orchestration/orchestrator.py](../src/orchestration/orchestrator.py): context-aware revalidation, interaction dispatch, assertion reading, and logging.
  - [src/compiler/ir_builder.py](../src/compiler/ir_builder.py), [src/compiler/compiler.py](../src/compiler/compiler.py), [templates/page_object.j2](../templates/page_object.j2), [templates/component.j2](../templates/component.j2): `context_chain` preservation in IR deduplication, `_enter_context()`, `_with_context()`, `_find_in_root()` with `finally` `default_content()` cleanup.
- **Core Mechanisms & Security/Reliability Invariants Enforced:**
  - `ContextHop` and `validate_context_chain_locators()` enforce CSS-only selectors for every `shadow` hop, any target locator inside a shadow context, and any `iframe` hop nested inside a shadow root (preventing W3C WebDriver `InvalidArgumentException` on `getShadowRoot()`).
  - `_run_in_context()` and compiled `_with_context()` execute `finally: switch_to.default_content()` guarded so cleanup exceptions never mask primary test/action errors.
  - `discover_virtualized_rows()` enforces `max_rendered_rows`, `max_scroll_iterations`, `max_duration_seconds`, and early stop on stagnation or bottom reached; reports `identity_mode="stable_id"` only when all rows expose `aria-rowindex`/`data-row-index`/`data-row-id`/`data-key`, otherwise honestly downgrading to `identity_mode="heuristic_text"` with `identity_reliable=False` and `reliability_warning`.
  - Cross-origin iframes nested inside Shadow DOM (`inside_shadow: true`) are intentionally skipped at MCP runtime (`extract_dom_snapshot`) rather than hacked via fragile JS workarounds.
- **Backward Compatibility Preserved:**
  - Legacy JSON logs and `TestWorkflowIR` documents without `context_chain` deserialize cleanly (`context_chain == []`).
  - Flat locators (`context_chain == []`) take the existing non-context code path in `page_object.j2`, `component.j2`, `Verifier`, and `Orchestrator`.
- **Automated Test Coverage Added:**
  - [tests/unit/test_models.py](../tests/unit/test_models.py): `test_context_hop_enforces_css_only_shadow_and_backward_compatibility`, `test_legacy_json_without_context_chain_deserializes_cleanly`.
  - [tests/unit/test_browser_intelligence.py](../tests/unit/test_browser_intelligence.py): `test_locator_engine_css_shadow_validation_and_context_snapshot_flags`.
  - [tests/unit/test_mcp_client.py](../tests/unit/test_mcp_client.py): `test_mcp_client_context_traversal_restores_default_content_and_reads_a11y`, `test_mcp_client_bounded_virtualized_table_discovery_stops_early`, `test_mcp_client_context_cleanup_covers_all_four_failure_cases`, `test_mcp_client_snapshot_cross_origin_skip_and_capability_matrix`, `test_mcp_client_virtualized_table_bounds_bottom_and_recycled_nodes`.
  - [tests/unit/test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py): `test_compiler_renders_nested_context_chains_with_css_shadow_and_finally_cleanup_ast`, `test_compiled_page_and_component_context_runtime_execution_and_cleanup`.
  - [tests/unit/test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py): `test_orchestrator_executes_and_logs_nested_context_hop_preserving_target_identity`.

#### Slice 4 — Gated Read-Only Visual Fallback & Fail-Closed PII Redactor (`0227508`)
- **Objective & Plan Alignment:** Satisfies **Milestone 4.0a Workstream 2 (Layer 4)** (gated read-only visual fallback for unresolvable/canvas/closed-shadow controls with mandatory local fail-closed PII screenshot redaction).
- **Key Modules, Classes & Functions Added/Modified:**
  - [src/browser/pii_redactor.py](../src/browser/pii_redactor.py) *(new)*: `PIIRedactionBlockedError`, `PIIRedactionResult`, `PIIScreenshotRedactor` (pure-Python PNG decoder/filter-reconstructor/encoder supporting color types `0, 2, 4, 6`, DPR verification, viewport-relative clamping, secret-text rect matching, metadata chunk stripping).
  - [src/orchestration/vision_client.py](../src/orchestration/vision_client.py) *(new)*: `VisualFallbackHint` (forbidding `<html`, `//@`, `normalize-space(`, `${`, `{{`), `VisionResult`, `VisionClient`, `OpenAICompatibleVisionClient`.
  - [src/browser/dom_distiller.js](../src/browser/dom_distiller.js): `collectVisualControls()`, `extractSensitiveRegions()` (scanning notifications/toasts/alerts, password/secret/financial/PII inputs & table cells, text patterns, closed shadow hosts, cross-origin iframes, and high-z-index opaque overlays).
  - [src/browser/mcp_client.py](../src/browser/mcp_client.py): `capture_in_memory_screenshot_bytes()` (calls `take_screenshot(output_path=None)`, rejects disk file paths), `extract_sensitive_regions()`.
  - [src/models/action_log.py](../src/models/action_log.py) & [src/execution/action_logger.py](../src/execution/action_logger.py): frozen `VisualRedactionRecord`, `WorkflowExecutionLog.visual_fallback_invocations` / `visual_trigger_reasons` / `visual_redaction_outcomes`, `ActionLogger.record_visual_event()`.
  - [src/orchestration/orchestrator.py](../src/orchestration/orchestrator.py): `_detect_visual_trigger()`, `_neutralize_visual_hint_text()`, `_run_gated_visual_fallback()`, `max_visual_fallbacks = 2` budget.
  - [src/browser/snapshot_manager.py](../src/browser/snapshot_manager.py) & [src/browser/capability_matrix.py](../src/browser/capability_matrix.py): `visual_controls` storage and `visual_redaction_configured` / `live_canvas_visual_verified` gating.
- **Core Mechanisms & Security/Reliability Invariants Enforced:**
  - **Strict Read-Only Isolation:** Vision output is validated against `VisualFallbackHint`, redacted against `SecretRedactor`, stripped of spoofed prompt delimiters (`<<<UNTRUSTED_VISUAL_HINT_*>>>`, etc.), and wrapped inside `<<<UNTRUSTED_VISUAL_HINT_START>>>...<<<UNTRUSTED_VISUAL_HINT_END>>>`. The vision helper never executes actions, grants permissions, or mutates `Orchestrator._pinned_model` / `_active_model`.
  - **Fail-Closed Local PII Protection:** `extractSensitiveRegions()` never receives raw secret values from Python; instead, it collects bounded non-password `text_candidates` and Python matches `SecretRedactor._secrets` locally. Any `uninspectable_regions` (closed shadow host, cross-origin iframe, opaque overlay), missing adapter extractor/in-memory capture, DPR/dimension mismatch, or unsupported PNG encoding raises `PIIRedactionBlockedError`, logs `blocked_fail_closed`, and escalates directly to `NEED_HUMAN` **without calling `vision_client.analyze()`**.
  - Re-encoded PNGs contain only `IHDR`, `IDAT`, and `IEND` chunks (all `tEXt`/`zTXt`/`iTXt`/`eXIf` metadata chunks are stripped).
- **Backward Compatibility Preserved:**
  - `vision_client=None` (default) disables Layer 4 triggers with zero overhead and zero visual events logged.
  - Legacy `WorkflowExecutionLog` JSON without `visual_*` fields defaults to `visual_fallback_invocations=0`, `visual_trigger_reasons=[]`, `visual_redaction_outcomes=[]`.
  - `TokenTelemetry` remains strictly 4 integer fields.
- **Automated Test Coverage Added:**
  - [tests/unit/test_pii_redactor.py](../tests/unit/test_pii_redactor.py) *(new)*: `test_pii_redactor_masks_filtered_rgb_and_rgba_pngs_and_strips_metadata`, `test_pii_redactor_fails_closed_on_all_safety_and_format_violations`, `test_pii_redactor_masks_grayscale_ztxt_and_clamps_padding`, `test_pii_redactor_supports_1x_css_fallback_and_blocks_overlay_filter_and_bad_candidates`.
  - [tests/unit/test_vision_client.py](../tests/unit/test_vision_client.py) *(new)*: `test_openai_compatible_vision_client_framing_and_usage`, `test_openai_compatible_vision_client_usage_none_and_fallback`, `test_openai_compatible_vision_client_redacts_secrets_on_http_and_url_errors`, `test_visual_fallback_hint_rejects_unsafe_or_extra_fields`.
  - [tests/unit/test_mcp_client.py](../tests/unit/test_mcp_client.py): `test_mcp_client_visual_controls_and_in_memory_screenshot_guard`, `test_mcp_client_capture_screenshot_omits_output_path_via_call_tool`.
  - [tests/unit/test_models.py](../tests/unit/test_models.py): `test_visual_redaction_telemetry_and_read_only_hint_contracts`.
  - [tests/unit/test_governance_and_orchestrator.py](../tests/unit/test_governance_and_orchestrator.py): `test_orchestrator_layer4_gated_visual_fallback_redacts_pii_and_keeps_model_pinned`, `test_orchestrator_layer4_triggers_a_b_d_and_secret_non_leakage`, `test_orchestrator_layer4_fail_closed_on_missing_adapter_dpr_mismatch_and_vision_error`, `test_orchestrator_layer4_delimiter_neutralization_policy_gating_and_vision_none`.

#### Workstream 4 — Two-Stage Benchmark Harness & Stage A Live Fixtures (`c8b8980` / `9242e0f`)
- **Objective & Plan Alignment:** Satisfies **Milestone 4.0a Workstream 4** (Stage A real-Chrome fixture verification and Stage B Live Discovery vs. 0-Token Replay benchmark harness with zero-token auditing).
- **Key Modules, Classes & Functions Added/Modified:**
  - [tests/benchmark/fixtures_server.py](../tests/benchmark/fixtures_server.py): `StageAFixtureCluster` runs two stdlib HTTP fixture servers on separate ports (enforcing true two-origin cross-origin iframe isolation with guaranteed `shutdown()` + `server_close()` cleanup) and deterministic endpoints (`/shadow-nested`, `/cross-origin`, `/cross-origin-in-shadow`, `/virtualized`, `/a11y-widgets`, `/canvas-pii`, `/search-filter`, `/checkout`, `/prompt-injection`).
  - [tests/benchmark/zero_token_audit.py](../tests/benchmark/zero_token_audit.py): `ZeroTokenReplayAuditor`, `is_llm_or_external_url()`, and subprocess `run_compiled_suite_with_zero_token_audit()` verify zero `OpenAICompatibleLLMClient.propose`, `OpenAICompatibleVisionClient.analyze`, and external/LLM `urllib.request.urlopen` calls while ignoring ChromeDriver and local-fixture loopback traffic (`verified_zero_token=True`).
  - [tests/benchmark/evaluator.py](../tests/benchmark/evaluator.py), [tests/benchmark/models.py](../tests/benchmark/models.py), [tests/benchmark/scenarios.py](../tests/benchmark/scenarios.py), [tests/benchmark/runner.py](../tests/benchmark/runner.py): separated Stage B scorecards (`Scorecard1Discovery`, `Scorecard2Replay`, `Scorecard3Security`), Wilson 95% CIs, `classify_failure()` (`infrastructure`/`application`/`agent`), exact Git SHA pinning via `git rev-parse HEAD`, and `evaluate_capability_matrix()`.
  - [tests/benchmark/test_stage_a_live_fixtures.py](../tests/benchmark/test_stage_a_live_fixtures.py), [tests/unit/test_benchmark_harness.py](../tests/unit/test_benchmark_harness.py), and [pytest.ini](../pytest.ini): 4 live Stage A Chrome/MCP tests covering all 6 `STAGE_A_SCENARIOS` + 6 unit tests covering harness invariants.

---

### 4. `BrowserCapabilityMatrix` Truthfulness Table

All 8 capabilities from [src/browser/capability_matrix.py](../src/browser/capability_matrix.py) under default evaluation (`live_*_verified=False`, `visual_redaction_configured=True`) vs. post-Stage-A live Chrome evaluation (user-reported at `9242e0f`):

| Capability | Default → Post-Stage-A Status | Implemented Runtime vs. Compiled Support | Verification Basis | Explicit Architectural Limits |
|---|---|---|---|---|
| `open_shadow_dom` | `partially_supported` → **`supported`** *(promoted in Stage A live run)* | **Runtime:** `dom_distiller.js` (`buildCssLocator` + recursive `shadowRoot` traversal); MCP `resolveInContext` JS hop traversal.<br>**Compiled:** `page_object.j2` / `component.j2` sequential `host.shadow_root.find_element(By.CSS_SELECTOR, ...)`. | Mocked adapter unit tests + **Stage A live Chrome (`STAGE_A_01`) & `verified_zero_token=True` subprocess replay** *(user-reported at `9242e0f`)*. | Strict **CSS-only** selectors inside Shadow DOM; XPath is rejected by `ContextHop` and `validate_context_chain_locators()`. |
| `closed_shadow_dom` | `unsupported` → **`unsupported`** *(unchanged)* | **Runtime:** Heuristically flags visible empty custom-element (`tag` containing `-`) hosts lacking `.shadowRoot` in `closed_shadow_hosts`.<br>**Compiled:** None (never fabricates locators). | Unit tests + **Stage A live Chrome (`STAGE_A_02`, `closed_shadow_detected=True`)** confirming heuristic flagging without fabricated locators. | Closed shadow roots are inaccessible to DOM/WebDriver `shadowRoot` APIs; traversal is unsupported by W3C WebDriver and blocks Layer 4 screenshots (`uninspectable_regions`). |
| `same_origin_iframe` | `partially_supported` → **`supported`** *(promoted in Stage A live run)* | **Runtime:** `dom_distiller.js` recurses `node.contentDocument`; MCP `frame` tool switches with `finally: switch_to_default_content()`.<br>**Compiled:** `EC.frame_to_be_available_and_switch_to_it` with `finally: switch_to.default_content()`. | Mocked MCP `frame` unit tests + **Stage A live Chrome (`STAGE_A_01`) & 0-token replay** *(user-reported at `9242e0f`)*. | Recursion depth capped at 6 context hops in `dom_distiller.js`. |
| `cross_origin_iframe` | `partially_supported` → **`partially_supported`** *(policy cap; live verified)* | **Runtime:** `extract_dom_snapshot()` iterates up to 5 top/parent-reachable `cross_origin_iframes`, switches driver frame, distills independently, and resets `default_content()`.<br>**Compiled:** `switch_to.frame` + `default_content()` cleanup. | Mocked MCP `frame` tests + **Stage A two-port live Chrome (`STAGE_A_03`) & 0-token replay** *(user-reported at `9242e0f`)*. | Subject to browser cross-origin restrictions; cross-origin iframes nested inside Shadow DOM (`inside_shadow=True`) are skipped at MCP runtime; triggers fail-closed block in Layer 4 PII redactor. |
| `nested_iframe_shadow_dom` | `partially_supported` → **`supported`** *(promoted in Stage A live run)* | **Runtime:** Typed `ContextHop` chain splitting (`_split_iframe_prefix` driver-frame prefix + JS `resolveInContext` remaining hops).<br>**Compiled:** `_enter_context()` / `_with_context()` tracking `current_root` and `in_shadow`. | Unit tests + **Stage A live Chrome (`STAGE_A_01`: `iframe->shadow` and `shadow->iframe`) & 0-token replay** *(user-reported at `9242e0f`)*. | An `iframe` hop nested after a `shadow` hop requires `strategy="css"`; if that inner iframe is cross-origin, MCP JS traversal stops with an explicit error. |
| `accessibility_inspection` | `partially_supported` → **`supported`** *(promoted in Stage A live run via `js_fallback`)* | **Runtime:** `read_accessibility_tree()` reads MCP `accessibility://current` resource when advertised, otherwise uses `js_fallback` (`getRole`, `getLabel`, `getAccessibilityDetails` in `dom_distiller.js`).<br>**Compiled:** N/A (discovery-time enrichment). | Unit tests + **Stage A live Chrome (`STAGE_A_05` ARIA combobox/listbox & modal scoping)** *(user-reported at `9242e0f`)*. | Depends on MCP server exposing `accessibility://current`; otherwise relies on DOM/ARIA JS fallback. |
| `virtualized_tables` | `partially_supported` → **`partially_supported`** *(policy cap; live verified)* | **Runtime:** `detectVirtualizedContainers()` + `discover_virtualized_rows()` bounded by `max_rendered_rows`, `max_scroll_iterations`, `max_duration_seconds`, stagnation, and scroll bottom.<br>**Compiled:** Not emitted as a special template construct. | Mocked `execute_script` tests + **Stage A live Chrome (`STAGE_A_04`: `stable_id` vs `heuristic_text`)** *(user-reported at `9242e0f`)*. | Top-level `document.querySelector` only (no nested/in-frame/in-shadow containers); off-screen unrendered rows require scrolling; without `aria-rowindex`/`data-row-index`/`data-row-id`/`data-key`, falls back to `heuristic_text` (`identity_reliable=False`). |
| `canvas_controls` | `partially_supported` → **`partially_supported`** *(honestly unpromoted after Stage A fail-closed screenshot)* | **Runtime:** `collectVisualControls()` + gated Layer 4 `PIIScreenshotRedactor` + read-only `OpenAICompatibleVisionClient`.<br>**Compiled:** Advisory hint only; requires resolvable DOM/context target to compile steps. | Pure-Python PNG redactor unit tests + **Stage A live Chrome (`STAGE_A_06`)**: `collectVisualControls()` & `extractSensitiveRegions()` succeeded, while `capture_in_memory_screenshot_bytes()` raised `PIIRedactionBlockedError` on `@angiejones/mcp-selenium@0.2.3`. | Fails closed to `NEED_HUMAN` on uninspectable surfaces, missing extractor/in-memory capture (`take_screenshot`), DPR mismatch, or PNG format violation; cannot infer arbitrary canvas-drawn PII lacking DOM semantics. |

---

### 5. Honest Verification Matrix (What Is Proven vs. Not Yet Proven)

| Verification Bucket | Proven / Checked Scope | Specific Evidence & Boundaries |
|---|---|---|
| **Verified by Automated Unit & E2E Tests** *(258 passed across Milestone 4.0a merge `9242e0f`; 246 passed at `0227508`)* | - Pydantic contracts (`LLMResponse`, `WorkflowInput`, `AllowedMutation`, `ApprovalRecord`, `ContextHop`, `VisualRedactionRecord`, `VisualFallbackHint`, `WorkflowExecutionLog`, `TestWorkflowIR`).<br>- Orchestrator turn loop, fill-batch auto-split, 3-state reconciliation, 5-tier authorization matrix, indirect prompt-injection blocking, 6-step approval verification, Layer 4 trigger/budget/redaction/marker-neutralization flows.<br>- `OpenAICompatibleLLMClient` & `OpenAICompatibleVisionClient` HTTP `429`/fallback/redaction behavior.<br>- `PIIScreenshotRedactor` PNG decode/unfilter/mask/re-encode & fail-closed guards.<br>- `SeleniumMCPClient` schema validation, `ContextHop` orchestration, `finally` frame resets, virtualized bounding, in-memory screenshot path rejection.<br>- `IRBuilder` / `Compiler` / `Validator` AST allowlist, Stage 2 Docker/PAC/host-resolver rules, and compiled Page Object/Component execution against stubbed WebDriver.<br>- `WorkbenchService` / FastAPI endpoints, SSE events, async approval wait/timeout/cancellation, secret redaction, process-tree cleanup, and `developer_confirmed` gating.<br>- Workstream 4 `test_benchmark_harness.py` (6 unit tests for `StageAFixtureCluster`, loopback URL filtering, `ZeroTokenReplayAuditor`, subprocess plugin, matrix promotion rules, scorecards). | **Mocking boundary:** Browser interactions, MCP stdio/session calls, Selenium WebDriver in unit tests, Docker CLI subprocesses, and LLM/Vision HTTP calls (`urlopen`) are mocked/stubbed in non-integration unit tests. |
| **Verified in Stage A Live Headless Chrome & Subprocess Replay** *(user-reported at `9242e0f`: 6/6 scenarios passed)* | - Live Chrome execution of `dom_distiller.js` against local two-port fixture server (`StageAFixtureCluster`): open Shadow DOM & `iframe->shadow` / `shadow->iframe` (`STAGE_A_01`), closed Shadow DOM detection (`STAGE_A_02`), two-port cross-origin iframe switching + `default_content()` cleanup + skipping `inside_shadow` cross-origin iframes (`STAGE_A_03`), bounded virtualized table scrolling (`STAGE_A_04`), ARIA widgets + visible modal scoping (`STAGE_A_05`), and `<canvas>`/`extractSensitiveRegions()` detection (`STAGE_A_06`).<br>- Subprocess 0-token compiled replay via `run_compiled_suite_with_zero_token_audit()` with `verified_zero_token=True`.<br>- Observed empirically that `@angiejones/mcp-selenium@0.2.3` `take_screenshot` triggers fail-closed `PIIRedactionBlockedError` in `capture_in_memory_screenshot_bytes()`, keeping `live_canvas_visual_verified=False`. | Exercised in real headless Chrome + MCP on local HTTP fixtures outside sandbox; live Stage A tests are marked `@pytest.mark.integration` and require unrestricted local Node/Chrome. |
| **Verified by Static Code Inspection / Syntax Checks** | - `src/browser/dom_distiller.js` valid JavaScript syntax (`node --check src\browser\dom_distiller.js` + `test_dom_distiller_javascript_syntax`).<br>- `git diff --check` clean.<br>- `config/settings.py`, `config/locator_rules.json`, `requirements.txt` confirmed untouched via `git diff 56e4a72b..9242e0f`. | Confirms syntactic validity, protected-file immutability, and code-level invariant wiring. |
| **Not Yet Verified in Live Runtime** | - Live multimodal vision endpoint calls via `OpenAICompatibleVisionClient` + live Layer 4 `PIIScreenshotRedactor` execution with a screenshot provider supporting `output_path=None`.<br>- Live **Stage B** interactive LLM discovery vs. 0-token replay benchmark scorecard runs (`STAGE_B_SCENARIOS` in `tests/benchmark/runner.py`). | Pending Stage B live LLM benchmark run and/or MCP screenshot server upgrade. |

---

### 6. Known Limitations, Privacy Boundaries & Non-Goals

- **Cross-Origin Iframe Nested Inside Shadow DOM:** Supported in compiled Python Selenium templates (`current_root.find_element(By.CSS_SELECTOR, hop["value"])` followed by `self.driver.switch_to.frame(frame_el)`), but **unsupported at MCP discovery/runtime** (`inside_shadow=True` is explicitly skipped in `extract_dom_snapshot()` and rejected in `resolveInContext()`) due to MCP JSON-RPC `frame` locator string limits. Intentionally avoids fragile JS workarounds.
- **Closed Shadow DOM:** Only heuristically detected (`tag` containing `-`, rendered non-zero rect, zero light-DOM children/text, no `shadowRoot`). Traversal is unsupported by W3C WebDriver/DOM APIs; never fabricates locators and fails closed to `NEED_HUMAN` (also blocking Layer 4 screenshots).
- **Virtualized Tables:** `readVirtualizedRows()` queries top-level `document.querySelector(containerSelector)` only (nested, in-frame, or in-shadow scroll containers are unsupported). Tables lacking `aria-rowindex`, `data-row-index`, `data-row-id`, or `data-key` fall back to `identity_mode="heuristic_text"` with `identity_reliable=False`, which cannot reliably distinguish identical rows under DOM node recycling.
- **Layer 4 Privacy Boundaries:**
  - [PIIScreenshotRedactor](../src/browser/pii_redactor.py) is pure-Python and supports **non-interlaced 8-bit PNG color types `0, 2, 4, 6`** only; indexed palettes (`color_type=3`), 16-bit depths, interlaced PNGs, CRC/scanline errors, missing viewport/DPR mismatches, or any `uninspectable_regions` fail closed with `PIIRedactionBlockedError`.
  - Requires `capture_in_memory_screenshot_bytes()` (`take_screenshot(output_path=None)`) and rejects returned file paths, but cannot control internal temp-file handling inside an external third-party MCP server process.
  - Cannot infer arbitrary PII rendered purely as pixels inside `<canvas>` or images when no DOM semantics/text exist.
- **Duplicate-Mutation / Unknown-Outcome Safety Boundaries:**
  - Three-state reconciliation (`CONFIRMED_COMPLETED`, `CONFIRMED_NOT_EXECUTED`, `UNKNOWN`) prioritizes deterministic evidence (transaction IDs, optional read-only probe, record list, alerts) and **never** treats an absent confirmation banner after a submit click as `CONFIRMED_NOT_EXECUTED`. Ambiguous submit timeouts fail closed as `UNKNOWN` -> `NEED_HUMAN`. No client-side engine can guarantee absolute zero duplicate backend mutations if an external backend neither accepts idempotency keys nor exposes observable state.
- **Deployment Scope (Non-Goal):** The FastAPI Workbench remains a single-developer local companion (`asyncio.Lock` + local run metadata files), not a multi-tenant server.

---

### 7. Repository Change Summary (`git diff --stat`)

Exact merge diff summary (`56e4a72b3eb806091d6d508d9126e2a3154f4a85..9242e0f` — **56 files changed, 13,183 insertions, 271 deletions**, combining Slices 1–4 `0227508` and Workstream 4 `c8b8980`):

- Slice 1–4 created files: `AGENTS.md`, `docs/ai_qa_agent_v4_1_implementation_plan.md`, `src/orchestration/history_manager.py`, `src/browser/capability_matrix.py`, `src/browser/pii_redactor.py`, `src/orchestration/vision_client.py`, `tests/unit/test_pii_redactor.py`, `tests/unit/test_vision_client.py`.
- **Additional files merged in `c8b8980` / `9242e0f` (Workstream 4):**
  - `pytest.ini` *(added `benchmark` marker)*
  - [tests/benchmark/__init__.py](../tests/benchmark/__init__.py)
  - [tests/benchmark/models.py](../tests/benchmark/models.py) *(227 lines)*
  - [tests/benchmark/scenarios.py](../tests/benchmark/scenarios.py) *(206 lines)*
  - [tests/benchmark/fixtures_server.py](../tests/benchmark/fixtures_server.py) *(631 lines)*
  - [tests/benchmark/zero_token_audit.py](../tests/benchmark/zero_token_audit.py) *(345 lines)*
  - [tests/benchmark/evaluator.py](../tests/benchmark/evaluator.py) *(446 lines)*
  - [tests/benchmark/runner.py](../tests/benchmark/runner.py) *(371 lines)*
  - [tests/benchmark/test_stage_a_live_fixtures.py](../tests/benchmark/test_stage_a_live_fixtures.py) *(409 lines)*
  - [tests/unit/test_benchmark_harness.py](../tests/unit/test_benchmark_harness.py) *(354 lines)*
  - [docs/milestone_4_0a_progress_report.md](./milestone_4_0a_progress_report.md)
  - [docs/implementation_report_milestone_4_0a_slices_1_to_4.md](./implementation_report_milestone_4_0a_slices_1_to_4.md)

---

### 8. Next Steps Roadmap

1. **Completed Milestone 4.0a Stage A Sign-Off (`9242e0f`):** Workstream 4 Stage A live Chrome fixtures passed (`6/6` scenarios) and Milestone 4.0a merged to `main` (`9242e0f`). Live **Stage B** interactive LLM runs (`STAGE_B_SCENARIOS`) remain available via `tests/benchmark/runner.py` when an approved LLM endpoint is attached.
2. **Active Milestone — Milestone 4.0b (Java Repository Integration on `feat/v4-0b-java-repo-integration`):**
   - **Slice 1 (Completed):** Incremental `tree-sitter-java` + SQLite FTS5 repository indexer (`repo_index.sqlite`) and acceptance test suite ([tests/unit/test_repo_indexer.py](../tests/unit/test_repo_indexer.py)).
   - **Slice 2 (Completed):** Auto-seeded, human-verified Flow Registry ([config/flow_registry.json](../config/flow_registry.json)) — Tier 1 compile-time reuse and strict audit provenance ([tests/unit/test_flow_registry.py](../tests/unit/test_flow_registry.py)).
   - **Slice 3 (Planned):** Four-layer evidence-based locator deduplication (`src/compiler/ir_builder.py` + `dom_distiller.js`).
   - **Slice 4 (Planned):** Native Java Selenium compiler backend (`templates/java/`, `src/compiler/java_backend.py`) adapted to inspected repository conventions and parser-aware unified `.patch` export (`src/compiler/patcher.py`) with SHA drift checks.
