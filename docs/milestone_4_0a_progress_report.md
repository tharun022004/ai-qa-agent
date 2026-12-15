# Milestone 4.0a Progress & Technical Status Report (Slices 1–4)

### 1. Executive Snapshot & Verified Git Metadata

- **Repository Branch:** `feat/v4-0a-core-hardening`
- **Verified Code Baseline Commit SHA (Slices 1–4):** `02275086ed826e0084b6155525cdc345d9b06557`
- **Merge-Base with `main`:** `56e4a72b3eb806091d6d508d9126e2a3154f4a85`
- **Commit History (`56e4a72b3eb806091d6d508d9126e2a3154f4a85..02275086ed826e0084b6155525cdc345d9b06557`):**
  - `0227508` — `feat(4.0a): slice 4 gated read-only visual fallback, fail-closed PII redactor, and audit hardening`
  - `5e2dfa1` — `feat(4.0a): slice 3 multi-layer browser intelligence, ContextHop, capability matrix, and audit hardening`
  - `ad18b54` — `feat(4.0a): slice 2 security hardening, 5-tier auth matrix, approval gate, and 3-stage isolation`
  - `06675a6` — `feat(4.0a): slice 1 orchestration hardening and 3-state reconciliation`
  - `9a276eb` — `docs: add AGENTS.md and v4.1 plan pinned to baseline 56e4a72`

- **Scope Status:**
  - **Completed (Milestone 4.0a, Slices 1–4):**
    - Slice 1: Workstream 1 (Deterministic Orchestration, Pinned-Model Fallback, Fill-Batch Eligibility, Modal-Scoped Snapshots, Structured Action Ledger, 3-State Business Reconciliation).
    - Slice 2: Workstream 3 (5-Tier Authorization Matrix, Indirect Prompt-Injection Defense, 6-Step Human Approval Gate, 3-Stage Security Boundary & Egress/Container Isolation).
    - Slice 3: Workstream 2 Layers 1–3 (DOM + Accessibility + `ContextHop` Traversal, CSS-only Shadow DOM, Bounded Virtualized Tables, `BrowserCapabilityMatrix`, Compiler `ContextHop` Generation).
    - Slice 4: Workstream 2 Layer 4 (Gated Read-Only Visual Fallback, Local Fail-Closed Pure-Python PNG PII Redactor, Visual Audit Telemetry).
  - **Remaining in Milestone 4.0a:** Workstream 4 — Two-Stage Benchmark Harness (`tests/benchmark/`: Stage A deterministic local HTML/HTTP fixtures and Stage B Live Discovery vs. 0-Token Replay benchmark + scorecards) and operational resilience gate verification.
  - **Deferred (Milestone 4.0b — Strictly Gated):** Incremental `tree-sitter-java` + SQLite FTS5 repository indexer (`repo_index.sqlite`), Verified Flow Registry (`config/flow_registry.json`), evidence-based locator deduplication, native Java Selenium compiler backend (`templates/java/`), and parser-aware `.patch` export.
- **Dependency & Protected-File Status:**
  - Verified via `git diff 56e4a72b3eb806091d6d508d9126e2a3154f4a85..02275086ed826e0084b6155525cdc345d9b06557 -- config/settings.py config/locator_rules.json requirements.txt`: **empty diff (completely untouched)**. Zero new external Python or Node dependencies were added; all new PNG parsing/redaction and HTTP/container controls use Python standard library modules (`struct`, `zlib`, `math`, `ipaddress`, `hashlib`, `urllib`).
- **Latest Local Verification Status (User-Reported, Pinned to Verified Code Baseline `02275086ed826e0084b6155525cdc345d9b06557`):**
  - Unit & non-integration suite (`pytest -m "not integration" -v`): **`246 passed, 2 deselected`** *(user-reported; pytest was not re-run during this read-only audit)*.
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

---

### 4. `BrowserCapabilityMatrix` Truthfulness Table

All 8 capabilities from [src/browser/capability_matrix.py](../src/browser/capability_matrix.py) under default evaluation (`live_*_verified=False`, `visual_redaction_configured=True`):

| Capability | Current Default Status | Implemented Runtime vs. Compiled Support | Verification Basis | Explicit Architectural Limits |
|---|---|---|---|---|
| `open_shadow_dom` | `partially_supported` *(becomes `supported` only when `live_open_shadow_verified=True`)* | **Runtime:** `dom_distiller.js` (`buildCssLocator` + recursive `shadowRoot` traversal); MCP `resolveInContext` JS hop traversal.<br>**Compiled:** `page_object.j2` / `component.j2` sequential `host.shadow_root.find_element(By.CSS_SELECTOR, ...)`. | Unit tests with mocked browser adapters, `LocatorEngine` CSS validation, and AST/runtime template tests. **Live browser pending.** | Strict **CSS-only** selectors inside Shadow DOM; XPath is rejected by `ContextHop` and `validate_context_chain_locators()`. |
| `closed_shadow_dom` | `unsupported` *(remains `unsupported` regardless of live flags)* | **Runtime:** Heuristically flags visible empty custom-element (`tag` containing `-`) hosts lacking `.shadowRoot` in `closed_shadow_hosts`.<br>**Compiled:** None (never fabricates locators). | Unit tests verifying heuristic flagging, `CapabilityMatrix` output, and fail-closed `NEED_HUMAN` escalation. | Closed shadow roots are inaccessible to DOM/WebDriver `shadowRoot` APIs; traversal is unsupported by W3C WebDriver and blocks Layer 4 screenshots (`uninspectable_regions`). |
| `same_origin_iframe` | `partially_supported` *(becomes `supported` when `live_same_origin_iframe_verified=True`)* | **Runtime:** `dom_distiller.js` recurses `node.contentDocument`; MCP `frame` tool switches with `finally: switch_to_default_content()`.<br>**Compiled:** `EC.frame_to_be_available_and_switch_to_it` with `finally: switch_to.default_content()`. | Unit tests with mocked MCP `frame` calls and 4 failure-path cleanup tests; compiled runtime stub tests. **Live browser pending.** | Recursion depth capped at 6 context hops in `dom_distiller.js`. |
| `cross_origin_iframe` | `partially_supported` *(stays `partially_supported` even when `live_cross_origin_iframe_verified=True`)* | **Runtime:** `extract_dom_snapshot()` iterates up to 5 top/parent-reachable `cross_origin_iframes`, switches driver frame, distills independently, and resets `default_content()`.<br>**Compiled:** `switch_to.frame` + `default_content()` cleanup. | Unit tests with mocked MCP `frame` switching and `inside_shadow` skip verification. **Live browser pending.** | Subject to browser cross-origin restrictions; cross-origin iframes nested inside Shadow DOM (`inside_shadow=True`) are skipped at MCP runtime; triggers fail-closed block in Layer 4 PII redactor. |
| `nested_iframe_shadow_dom` | `partially_supported` *(becomes `supported` when `live_nested_chain_verified=True`)* | **Runtime:** Typed `ContextHop` chain splitting (`_split_iframe_prefix` driver-frame prefix + JS `resolveInContext` remaining hops).<br>**Compiled:** `_enter_context()` / `_with_context()` tracking `current_root` and `in_shadow`. | Unit tests with mocked adapters, `IRLocator` validation, and compiled AST/stub runtime tests. **Live browser pending.** | An `iframe` hop nested after a `shadow` hop requires `strategy="css"`; if that inner iframe is cross-origin, MCP JS traversal stops with an explicit error. |
| `accessibility_inspection` | `partially_supported` *(becomes `supported` when `live_accessibility_verified=True`)* | **Runtime:** `read_accessibility_tree()` reads MCP `accessibility://current` resource when advertised, otherwise uses `js_fallback` (`getRole`, `getLabel`, `getAccessibilityDetails` in `dom_distiller.js`).<br>**Compiled:** N/A (discovery-time enrichment). | Unit tests covering both `mcp_resource` (`accessibility://current`) and `js_fallback` enrichment paths. **Live browser pending.** | Depends on MCP server exposing `accessibility://current`; otherwise relies on DOM/ARIA JS fallback. |
| `virtualized_tables` | `partially_supported` *(stays `partially_supported` even when `live_virtualized_verified=True`)* | **Runtime:** `detectVirtualizedContainers()` + `discover_virtualized_rows()` bounded by `max_rendered_rows`, `max_scroll_iterations`, `max_duration_seconds`, stagnation, and scroll bottom.<br>**Compiled:** Not emitted as a special template construct. | Unit tests mocking `execute_script` batches for bounding, early stop, bottom reached, and recycled-node rows. **Live browser pending.** | Top-level `document.querySelector` only (no nested/in-frame/in-shadow containers); off-screen unrendered rows require scrolling; without `aria-rowindex`/`data-row-index`/`data-row-id`/`data-key`, falls back to `heuristic_text` (`identity_reliable=False`). |
| `canvas_controls` | `partially_supported` *(becomes `supported` when `live_canvas_visual_verified=True` and `visual_redaction_configured=True`; `unsupported` if `visual_redaction_configured=False`)* | **Runtime:** `collectVisualControls()` + gated Layer 4 `PIIScreenshotRedactor` + read-only `OpenAICompatibleVisionClient`.<br>**Compiled:** Advisory hint only; requires resolvable DOM/context target to compile steps. | Pure-Python PNG redactor unit tests, vision HTTP mock tests, and orchestrator Layer 4 unit tests. **Live browser pending.** | Fails closed to `NEED_HUMAN` on uninspectable surfaces, missing extractor/in-memory capture, DPR mismatch, or PNG format violation; cannot infer arbitrary canvas-drawn PII lacking DOM semantics. |

---

### 5. Honest Verification Matrix (What Is Proven vs. Not Yet Proven)

| Verification Bucket | Proven / Checked Scope | Specific Evidence & Boundaries |
|---|---|---|
| **Verified by Automated Unit & E2E Tests** *(246 passed, 2 deselected — user-reported against verified code baseline `0227508`)* | - Pydantic contracts (`LLMResponse`, `WorkflowInput`, `AllowedMutation`, `ApprovalRecord`, `ContextHop`, `VisualRedactionRecord`, `VisualFallbackHint`, `WorkflowExecutionLog`, `TestWorkflowIR`).<br>- Orchestrator turn loop, fill-batch auto-split, 3-state reconciliation, 5-tier authorization matrix, indirect prompt-injection blocking, 6-step approval verification, Layer 4 trigger/budget/redaction/marker-neutralization flows.<br>- `OpenAICompatibleLLMClient` & `OpenAICompatibleVisionClient` HTTP `429`/`Retry-After`/fallback/redaction behavior.<br>- `PIIScreenshotRedactor` PNG decode/unfilter/mask/re-encode & fail-closed guards.<br>- `SeleniumMCPClient` schema validation, `ContextHop` orchestration, `finally` frame resets, virtualized bounding, in-memory screenshot path rejection.<br>- `IRBuilder` / `Compiler` / `Validator` AST allowlist, Stage 2 Docker/PAC/host-resolver rules, and compiled Page Object/Component execution against stubbed WebDriver.<br>- `WorkbenchService` / FastAPI endpoints, SSE events, async approval wait/timeout/cancellation, secret redaction, process-tree cleanup, and `developer_confirmed` gating. | **Mocking boundary:** Browser interactions, MCP stdio/session calls, Selenium WebDriver in compiled runtime tests, Docker CLI subprocesses, and LLM/Vision HTTP calls (`urlopen`) are mocked/stubbed in unit tests. Integration tests (`-m integration`) were deselected (`2 deselected`). |
| **Verified by Static Code Inspection / Syntax Checks** | - `src/browser/dom_distiller.js` valid JavaScript syntax (`node --check src\browser\dom_distiller.js` — user-reported + verified via `test_dom_distiller_javascript_syntax`).<br>- `git diff --check` clean (user-reported).<br>- `config/settings.py`, `config/locator_rules.json`, `requirements.txt` confirmed untouched via `git diff <merge-base>..0227508`.<br>- Exact symbol names, invariants, defaults, and capability matrix statuses verified by direct file inspection in this session. | Confirms syntactic validity, protected-file immutability, and code-level invariant wiring; does not exercise live Chrome DOM APIs or real external servers. |
| **Not Yet Verified in Live Runtime** | - Real Chrome execution of `dom_distiller.js` across open/closed Shadow DOM, same-origin/cross-origin iframes, virtualized tables, and opaque overlays.<br>- Real Selenium MCP `take_screenshot` behavior when `outputPath` is omitted (`output_path=None`).<br>- Real Chrome `extractSensitiveRegions()` DPR/coordinate alignment on Windows 11 display scaling (`dpr != 1`).<br>- Live multimodal vision endpoint calls via `OpenAICompatibleVisionClient`.<br>- Live Stage A deterministic fixture runs and Stage B Live Discovery vs. 0-Token Replay benchmark scorecards (`tests/benchmark/`). | Pending **Workstream 4** benchmark harness and live Chrome integration runs. |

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

Exact diff summary for `56e4a72b3eb806091d6d508d9126e2a3154f4a85..02275086ed826e0084b6155525cdc345d9b06557`:

```text
 AGENTS.md                                      |   29 +
 docs/ai_qa_agent_v4_1_implementation_plan.md   |  342 +++++
 src/browser/__init__.py                        |   16 +
 src/browser/capability_matrix.py               |  161 +++
 src/browser/dom_distiller.js                   |  924 +++++++++++++-
 src/browser/locator_engine.py                  |  108 ++
 src/browser/mcp_client.py                      |  590 ++++++++-
 src/browser/pii_redactor.py                    |  341 +++++
 src/browser/snapshot_manager.py                |  132 +-
 src/compiler/compiler.py                       |   10 +-
 src/compiler/ir_builder.py                     |   30 +-
 src/compiler/validator.py                      |  207 +++
 src/execution/__init__.py                      |    4 +
 src/execution/action_logger.py                 |   86 ++
 src/execution/policy_engine.py                 |  485 +++++++-
 src/execution/retry_manager.py                 |   76 ++
 src/execution/verifier.py                      |  241 +++-
 src/models/__init__.py                         |   13 +-
 src/models/action_log.py                       |   68 +-
 src/models/ir.py                               |   44 +-
 src/models/llm_contract.py                     |   11 +
 src/models/workflow.py                         |   17 +
 src/orchestration/__init__.py                  |    3 +
 src/orchestration/history_manager.py           |  143 +++
 src/orchestration/llm_client.py                |   72 +-
 src/orchestration/orchestrator.py              | 1111 ++++++++++++++++-
 src/orchestration/vision_client.py             |  175 +++
 src/web/app.py                                 |   14 +
 src/web/schemas.py                             |   13 +
 src/web/service.py                             |  174 ++-
 src/web/static/app.js                          |   63 +-
 src/web/static/index.html                      |   13 +
 templates/component.j2                         |  186 ++-
 templates/conftest.j2                          |    6 +
 templates/page_object.j2                       |  186 ++-
 tests/unit/test_browser_intelligence.py        |  211 +++-
 tests/unit/test_compiler_and_validator.py      |  385 +++++-
 tests/unit/test_governance_and_orchestrator.py | 1591 ++++++++++++++++++++++++
 tests/unit/test_llm_client.py                  |  108 ++
 tests/unit/test_mcp_client.py                  |  566 +++++++++
 tests/unit/test_models.py                      |  276 +++-
 tests/unit/test_pii_redactor.py                |  311 +++++
 tests/unit/test_vision_client.py               |  196 +++
 tests/unit/test_web_workbench.py               |  237 +++-
 44 files changed, 9704 insertions(+), 271 deletions(-)
```

**Newly Created Files (`A` in `git diff --name-status` across baseline + Slices 1–4):**
- [AGENTS.md](../AGENTS.md) *(baseline commit `9a276eb`)*
- [docs/ai_qa_agent_v4_1_implementation_plan.md](./ai_qa_agent_v4_1_implementation_plan.md) *(baseline commit `9a276eb`)*
- [src/orchestration/history_manager.py](../src/orchestration/history_manager.py) *(Slice 1)*
- [src/browser/capability_matrix.py](../src/browser/capability_matrix.py) *(Slice 3)*
- [src/browser/pii_redactor.py](../src/browser/pii_redactor.py) *(Slice 4)*
- [src/orchestration/vision_client.py](../src/orchestration/vision_client.py) *(Slice 4)*
- [tests/unit/test_pii_redactor.py](../tests/unit/test_pii_redactor.py) *(Slice 4)*
- [tests/unit/test_vision_client.py](../tests/unit/test_vision_client.py) *(Slice 4)*

---

### 8. Next Steps Roadmap

1. **Immediate Next Step — Milestone 4.0a Workstream 4 (Two-Stage Benchmark Harness & Operational Resilience):**
   - **Stage A — Local Deterministic HTML/HTTP Fixtures (`tests/benchmark/`):** Exercise real headless/headed Chrome + Selenium MCP against controlled local test pages covering Layers 1–4 (open Shadow DOM, closed Shadow DOM fail-closed, same-origin/cross-origin iframes, virtualized tables, `<canvas>` + PII redaction, modal scoping, multi-page forms, session expiry, and 0-token compiled replay). Verify real MCP `take_screenshot` in-memory behavior and `extractSensitiveRegions()` DPR scaling on Windows 11.
   - **Stage B — Live Discovery vs. 0-Token Replay Benchmark:** Produce separated Scorecards 1, 2, and 3 (Task/First-Attempt/Recovery Success Rates, 20× Replay Reproducibility, and **0 observed** False Completion / Unauthorized Mutation release gates) plus comparative Cost-per-Successful-Workflow telemetry, all pinned to the verified Git SHA.
   - **Milestone 4.0a Gate Sign-Off:** Review Stage A/B empirical results and operational resilience (crash/cookie/process-tree cleanup + end-to-end observability traces) before lifting the Milestone 4.0b gate.

2. **After Gate Sign-Off — Milestone 4.0b (Java Repository Integration):**
   - Incremental `tree-sitter-java` + SQLite FTS5 repository indexer (`repo_index.sqlite`) and acceptance test suite (`tests/unit/test_repo_indexer.py`).
   - Auto-seeded, human-verified Flow Registry (`config/flow_registry.json`) — Tier 1 compile-time reuse first.
   - Four-layer evidence-based locator deduplication (`src/compiler/ir_builder.py` + `dom_distiller.js`).
   - Native Java Selenium compiler backend (`templates/java/`, `src/compiler/java_backend.py`) adapted to inspected repository conventions and parser-aware unified `.patch` export (`src/compiler/patcher.py`) with SHA drift checks.
