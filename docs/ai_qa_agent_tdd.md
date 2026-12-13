# Technical Design Document: Low-Token AI Automation Script Generator (v3.1)

**Document Type:** Complete Architecture & Implementation Specification (Copilot-Ready)  
**Status:** Finalized for Gate 1 (MVP) Implementation & Gate 2 (Production) Hardening  
**Target Audience:** QA Engineering Team, Senior Software Architect, and GitHub Copilot Agent Mode  
**Core Stack:** Python 3.11+, Pydantic v2, Selenium 4, Official Python MCP SDK (`mcp==2.3.0`), `@angiejones/mcp-selenium@0.2.3`, `pytest`, `pytest-html`, Jinja2

---

## 1. Executive Summary & Core Architectural Principle

This document is the complete, self-contained specification for an AI-assisted QA automation system that converts natural-language test workflows into standalone, maintainable, `pytest`-executable Selenium scripts.

### The Fundamental Boundary: Intelligence vs. Authority
To ensure enterprise reliability, security, and maintainability, the system enforces a strict separation of responsibilities:

* **LLM — Intelligence (Untrusted Advisor):** Understands the natural-language goal, identifies target UI elements by integer ID, proposes the next action, suggests expected outcomes, and requests human intervention when uncertain.
* **Deterministic Engine — Authority (Enforcer):** Validates all schemas and locators, enforces security and action-risk policies, executes browser interactions, verifies business outcomes, authorizes workflow completion, and compiles/validates the final `pytest` code.

If the LLM makes a wrong or unsafe proposal, the deterministic layer blocks it. Once compiled, the generated `pytest` suite runs with **zero LLM dependency** and **0 LLM tokens**.

---

## 2. System Architecture: 7 Layers + 4 Cross-Cutting Capabilities

| Layer | Internal Modules | Responsibility |
| :--- | :--- | :--- |
| **1. Workflow Input & Config** | `config/settings.py`, `src/models/workflow.py` | Parses target URL, plain-English steps, and `value_ref` pointers. Loads trusted `allowed_domains` and locator rules strictly from local config. |
| **2. Orchestration Layer** | `src/orchestration/orchestrator.py`, `llm_client.py`, `history_manager.py` | Manages the agent loop, structured JSON LLM calls, sliding-window history pruning, and token telemetry. |
| **3. Browser Intelligence Layer** | `src/browser/dom_distiller.js`, `locator_engine.py`, `snapshot_manager.py`, `state_detector.py` | Extracts interactable elements, runs 4-layer locator validation, tracks DOM mutations, masks XPaths behind integer IDs, and detects SPA transitions. |
| **4. Selenium MCP Execution Layer** | `src/browser/mcp_client.py` | Connects via official Python `mcp==2.3.0` stdio client to `@angiejones/mcp-selenium@0.2.3` for isolated browser sessions and WebDriver control. |
| **5. Verification & Recovery Layer** | `src/execution/policy_engine.py`, `verifier.py`, `retry_manager.py`, `completion_gate.py`, `action_logger.py` | Enforces risk/security policies, executes two-level verification (execution + outcome assertions), manages safe retries, authorizes completion, and writes `action_log.json`. |
| **6. IR & Deterministic Compiler** | `src/compiler/ir_builder.py`, `compiler.py`, `templates/*.j2` | Transforms `action_log.json` into a validated Pydantic **Test Workflow IR**, then renders `pages/`, `components/`, and `tests/` via Jinja2 (0 LLM tokens). |
| **7. Validation & Reporting Layer** | `src/compiler/validator.py`, `pytest-html` | Runs the 7-stage validation pipeline (`ast.parse()`, import allowlist, `pytest --collect-only`, standalone execution) and generates reports. |

### Four Cross-Cutting Capabilities
1. **Workflow Completion Manager:** Enforces preconditions, postconditions, and the Workflow Completion Gate.
2. **DOM State & Locator Lifecycle:** Manages `MutationObserver` signals, snapshot invalidation, and pre-action revalidation.
3. **Test Data & Session Manager:** Guarantees one isolated browser session per workflow, unique `execution_id`s, cookie/storage teardown, and MCP disconnect recovery.
4. **Execution Governance:** Enforces deterministic action-risk policies, trusted domain allowlists, secret redaction, sandboxed script execution, and operational observability.

---

## 3. Complete End-to-End Execution Flow

Every workflow executes through the following deterministic 12-step pipeline:

1. **Session & Config Initialization:** The Orchestrator loads trusted `config/settings.py` (including `allowed_domains`), generates a unique `execution_id`, validates `start_url` against `allowed_domains`, and opens an isolated browser session via `SeleniumMCPClient` (`start_browser` → `navigate`).
2. **DOM Distillation & Mutation Hook:** The Orchestrator injects `dom_distiller.js` via `execute_script`. The script extracts visible, enabled, unobstructed interactive elements, normalizes accessible text, computes relative XPaths, verifies uniqueness (`match_count == 1`), and attaches a lightweight `MutationObserver` change counter. Native `<input type="button|submit|reset">` controls use the button role and derive their accessible label from ARIA naming, then `value`, then `title`, with default “Submit”/“Reset” labels for unnamed submit/reset controls. If a Tier-6 text locator is ambiguous, it may scope the text XPath to a unique stable ancestor such as a landmark, unique non-dynamic ID, or stable structural class; it must not use absolute document paths or generated/hash classes.
3. **Snapshot Versioning & XPath Masking:** `SnapshotManager` assigns a new versioned `snapshot_id` (e.g., `page_001`), stores the local `{id: LocatorMetadata}` map in memory, and formats a stripped `ID|tag|label` list with **zero XPaths** for the LLM. The 120-row cap prioritizes goal relevance, keeps header/navigation content ahead of footer/tag-cloud content on ties, and preserves landmark context, including sidebars.
4. **LLM Proposal (Intelligence):** The Orchestrator sends the current step goal, active `snapshot_id`, compact `ELEMENTS` list (wrapped in untrusted-data delimiters), and pruned history summary to the LLM. The LLM returns a strict JSON `LLMResponse` containing `proposed_status`, `actions`, and `assertions`.
5. **Schema, Snapshot & Security Validation (Authority):** `PolicyEngine` validates the JSON against Pydantic models, rejects expired `snapshot_id` values, enforces `allowed_domains`, classifies action risk deterministically (`read_only`, `reversible_ui`, `state_changing`, `destructive`), and resolves any `value_ref` pointers locally from `os.environ`.
6. **Pre-Action Locator Revalidation:** Immediately before each browser interaction, `LocatorEngine` checks the `MutationObserver` signal and revalidates that the target locator is still unique, visible, enabled, in-viewport, and unobstructed. It normalizes whitespace in both stored and live semantic text before comparison, so equivalent line-break/space formatting does not invalidate a locator. Live input-button metadata uses the same implicit button role and ARIA/value/title accessible-name precedence as DOM distillation. If invalidated, it refreshes the snapshot instead of clicking blindly.
7. **Live Browser Execution (Selenium MCP):** `SeleniumMCPClient` executes the validated action (`interact`, `send_keys`, `navigate`) using the real XPath from local memory and Selenium explicit waits (`WebDriverWait`).
8. **Two-Level Verification & Safe Recovery:**
   * **Execution Verification:** Confirms Selenium completed the interaction without exceptions.
   * **Outcome Verification:** Evaluates operator-based assertions (`assert_visible`, `assert_text`, `assert_url`, `assert_attribute`, `assert_count`, `assert_value`) via `verifier.py`.
   * **Classified Retry:** On failure, `RetryManager` checks failure type and risk class. Automatic retries are **strictly blocked** for `state_changing`, `destructive`, or unknown-outcome actions.
9. **Structured Logging & History Pruning:** `ActionLogger` appends the verified step, locator metadata, assertion results, retry count, and `TokenTelemetry` to `action_log.json`. On page/state change, `HistoryManager` drops the previous `ELEMENTS` block from LLM history and retains only a one-line summary.
10. **Workflow Completion Gate:** When the LLM returns `proposed_status: "PROPOSE_DONE"`, `CompletionGate` verifies that all required steps executed, all mandatory assertions passed, and no unresolved failures exist. Only then is the workflow marked `COMPLETE` and the browser session closed (`close_session`).
11. **Typed IR & Zero-Token Compilation:** `ir_builder.py` converts `action_log.json` into a validated Pydantic `TestWorkflowIR` (`workflow_ir.json`). `compiler.py` renders `pages/*.py`, `components/*.py`, and `tests/test_*.py` via Jinja2 templates using **0 LLM tokens**.
12. **Compiler Validation & Standalone Execution:** `validator.py` runs `ast.parse()`, checks AST imports against the strict allowlist, runs `pytest --collect-only`, and executes the generated `pytest` suite independently with **no LLM connected**.

---

## 4. Exact Repository Structure

```text
ai-qa-agent/
├── .github/
│   └── copilot-instructions.md      # Persistent rules for GitHub Copilot Agent Mode
├── docs/
│   └── ai_qa_agent_tdd.md           # This specification (v3.1)
├── config/
│   ├── settings.py                  # Trusted allowed_domains, MCP command, timeouts
│   └── locator_rules.json           # 8-tier XPath priority & dynamic-ID regex rules
├── src/
│   ├── models/
│   │   ├── workflow.py              # WorkflowInput schema
│   │   ├── llm_contract.py          # Strict LLMResponse & assertion operator schemas
│   │   ├── action_log.py            # VerifiedActionStep, AssertionRecord, TokenTelemetry
│   │   └── ir.py                    # Typed TestWorkflowIR schema
│   ├── browser/
│   │   ├── dom_distiller.js         # Injected JS distiller, XPath generator & MutationObserver
│   │   ├── locator_engine.py        # 4-layer locator validation & pre-action revalidator
│   │   ├── snapshot_manager.py      # snapshot_id lifecycle & XPath-masked prompt builder
│   │   ├── state_detector.py        # Multi-signal SPA state transition detector
│   │   └── mcp_client.py            # Official Python mcp==2.3.0 stdio client for Selenium MCP
│   ├── execution/
│   │   ├── policy_engine.py         # Risk classifier, domain allowlist, value_ref & redaction
│   │   ├── verifier.py              # Execution + operator-based outcome assertion engine
│   │   ├── retry_manager.py         # Classified retry & unknown-outcome guard
│   │   ├── completion_gate.py       # Deterministic workflow completion authority
│   │   └── action_logger.py         # Structured JSON logger & token telemetry writer
│   ├── orchestration/
│   │   ├── llm_client.py            # Abstract LLMClient + structured JSON implementation
│   │   ├── history_manager.py       # Sliding-window prompt history pruner
│   │   └── orchestrator.py          # Main agent execution loop
│   └── compiler/
│       ├── ir_builder.py            # action_log.json -> validated TestWorkflowIR
│       ├── compiler.py              # Deterministic Jinja2 renderer (0 LLM tokens)
│       └── validator.py             # AST syntax, import allowlist & pytest collection checks
├── templates/
│   ├── page_object.j2               # Page Object Model class template
│   ├── component.j2                 # Reusable UI component template
│   └── test_script.j2               # Standalone pytest + Selenium 4 test template
├── tests/
│   ├── fixtures/                    # Local HTML/Flask test app for live E2E tests
│   ├── unit/                        # Fast unit tests (models, browser, governance, MCP mocks)
│   ├── integration/                 # Live @angiejones/mcp-selenium@0.2.3 integration tests
│   └── e2e/                         # Compiler E2E & Full Workflow E2E tests
├── examples/
│   └── pending_orders_workflow.json # Sample MVP workflow input
├── logs/                            # action_log.json, workflow_ir.json, screenshots
├── output/                          # Generated standalone pytest + POM project
├── requirements.txt                 # Pinned Python dependencies
└── main.py                          # CLI entry point
```

---

## 5. Core Data Contracts & Prompt Formats

### 5.1. Workflow Input (`workflow_input.json`)
Secrets are referenced via `value_ref` keys resolved locally from `os.environ`. `allowed_domains` is **never** accepted from workflow input—it is loaded strictly from `config/settings.py`.

```json
{
  "test_name": "verify_pending_orders_filter",
  "start_url": "https://staging.example.com/login",
  "steps": [
    "Log in using QA_EMAIL and QA_PASSWORD",
    "Navigate to the Orders page",
    "Filter orders by status 'Pending'",
    "Verify at least one pending order row is visible"
  ],
  "value_refs": ["QA_EMAIL", "QA_PASSWORD"],
  "expected_assertions": [
    "URL contains /orders",
    "Pending order row count >= 1"
  ]
}
```

### 5.2. Compact LLM Prompt Payload (Zero XPaths, Untrusted Data Delimiters)
The Orchestrator sends only the stripped element list wrapped in explicit data delimiters:

```text
SNAPSHOT_ID: page_001
CURRENT_URL: https://staging.example.com/login
GOAL: Log in using QA_EMAIL and QA_PASSWORD
HISTORY_SUMMARY:
- Opened https://staging.example.com/login
<<<UNTRUSTED_PAGE_ELEMENTS_START>>>
0|input|Email
1|input|Password
2|button|Sign In
3|a|Forgot Password?
<<<UNTRUSTED_PAGE_ELEMENTS_END>>>
```

Before prompt construction, sanitize `CURRENT_URL`: remove URL userinfo, preserve query parameter names while replacing every value with `[REDACTED]`, and omit the fragment. This sanitization is for the LLM prompt only; browser navigation, live URL assertions, action logging, and page-path grouping continue to use their runtime URLs.

### 5.3. Strict LLM Output Contract (`LLMResponse`)
The LLM never outputs free-form `thought` strings, `idempotent` flags, or `COMPLETE` status:

```json
{
  "snapshot_id": "page_001",
  "proposed_status": "CONTINUE",
  "actions": [
    { "cmd": "fill", "id": 0, "value_ref": "QA_EMAIL" },
    { "cmd": "fill", "id": 1, "value_ref": "QA_PASSWORD" },
    { "cmd": "click", "id": 2 }
  ],
  "assertions": [
    { "cmd": "assert_url", "operator": "contains", "expected": "/dashboard" }
  ]
}
```
* **Allowed `proposed_status`:** `CONTINUE`, `PROPOSE_DONE`, `FAIL`, `NEED_HUMAN`.
* **Allowed `cmd`:** `click`, `fill`, `select`, `assert_visible`, `assert_text`, `assert_url`, `assert_attribute`, `assert_count`, `assert_value`.
* **Action placement:** `actions` contains only `click`, `fill`, and `select`; assertions belong in `assertions`. The orchestrator must still safely process a valid `assert_*` item if one appears in `actions`, at its exact position before subsequent actions.
* **Multi-page turn planning:** Never combine an assertion about the current page with a navigation action to a different page in the same turn. Emit only the current-page assertion first with `actions: []` and `proposed_status: "CONTINUE"`, then navigate on the next turn. Do not repeat steps or assertions that history shows have already executed and passed.
* **Allowed Assertion Operators:** `equals`, `contains`, `regex`, `gte`, `lte`, `not_visible`, `is_enabled`, `changed_from_previous`.

### 5.4. Locator Metadata & 4-Layer Validation
`dom_distiller.js` and `locator_engine.py` follow the 8-tier priority order (`data-testid` $\to$ `data-cy` $\to$ stable `id` $\to$ `role`+accessible name $\to$ `name` $\to$ `<label>` $\to$ `placeholder` $\to$ normalized text) and enforce:
1. **Uniqueness:** `document.evaluate` count `=== 1`.
2. **Semantic:** Matches expected tag, ARIA role, and accessible name.
3. **Context:** Captures enclosing form/section container.
4. **Pre-Action Interactability:** Verifies presence, `getComputedStyle` visibility, enabled state (`!disabled`, `!aria-disabled`), viewport/scroll, unobstructed click point (`document.elementsFromPoint`), and Selenium `WebDriverWait` as final authority.

```json
{
  "element_id": 2,
  "tag": "button",
  "role": "button",
  "accessible_name": "Sign In",
  "context_container": "form#login-form",
  "locator_type": "xpath",
  "locator": "//button[@data-testid='sign-in-btn']",
  "stability_score": "HIGH"
}
```

### 5.5. Verified Action Log (`action_log.json`)
```json
{
  "execution_id": "exec_20261211_001",
  "test_name": "verify_pending_orders_filter",
  "status": "COMPLETE",
  "steps": [
    {
      "step_id": 1,
      "snapshot_id": "page_001",
      "page_url": "/login",
      "action": "click",
      "locator": {
        "type": "xpath",
        "value": "//button[@data-testid='sign-in-btn']",
        "stability_score": "HIGH"
      },
      "execution_status": "success",
      "verification_status": "passed",
      "retry_count": 0,
      "timestamp": "2026-12-11T10:00:00Z"
    }
  ],
  "assertions": [
    {
      "step_id": 1,
      "cmd": "assert_url",
      "operator": "contains",
      "expected": "/dashboard",
      "actual": "https://staging.example.com/dashboard",
      "passed": true
    }
  ],
  "token_telemetry": {
    "input_tokens": 1420,
    "output_tokens": 210,
    "llm_calls": 4,
    "retry_tokens": 0
  }
}
```

### 5.6. Typed Intermediate Representation (`workflow_ir.json`)
`ir_builder.py` compiles `action_log.json` into a validated Pydantic `TestWorkflowIR` before Jinja2 rendering:

```json
{
  "test_name": "verify_pending_orders_filter",
  "preconditions": ["seed_pending_order"],
  "teardown": ["cleanup_seeded_orders", "close_browser_session"],
  "pages": ["LoginPage", "OrdersPage"],
  "components": ["NavigationBar", "OrdersFilterBar"],
  "steps": [
    {
      "step_id": 1,
      "page": "LoginPage",
      "component": null,
      "action": "fill",
      "locator_ref": "email_input",
      "value_ref": "QA_EMAIL"
    }
  ],
  "assertions": [
    {
      "step_id": 5,
      "page": "OrdersPage",
      "component": "OrdersFilterBar",
      "cmd": "assert_count",
      "locator_ref": "pending_order_rows",
      "operator": "gte",
      "expected": 1
    }
  ]
}
```

---

## 6. Selenium MCP Integration Specification

* **Pinned Server:** `npx -y @angiejones/mcp-selenium@0.2.3`
* **Python Client:** Official `mcp==2.3.0` SDK over stdio transport (`src/browser/mcp_client.py`).
* **Tool Discovery:** On connection, `SeleniumMCPClient` calls `list_tools()` and validates outgoing tool arguments against the live discovered schemas.
* **Verified Tools Used:** `start_browser`, `navigate`, `interact`, `send_keys`, `get_element_text`, `get_element_attribute`, `execute_script`, `take_screenshot`, `diagnostics`, `close_session`.
* **Current URL Resolution:** Implemented via `execute_script` returning `window.location.href` (rather than assuming a native `get_current_url` tool).

---

## 7. Deterministic Policies: Completion Gate, Risk Engine & Security

### 7.1. Workflow Completion Gate (`completion_gate.py`)
Authorizes `COMPLETE` **only** when:
1. All required workflow steps are accounted for.
2. All required actions executed without unresolved errors.
3. All mandatory assertions passed with verified outcomes.
4. No `NEED_HUMAN` or policy-violation flags are active.

Assign completion assertion IDs from the sequence of passed assertions, not from total attempts, so a failed assertion does not leave an unfillable required ID. Preserve a bounded history summary across turns with completed steps, passed assertion count, recent action/assertion outcomes, and the gate reason. If unresolved errors exist and the model proposes completion, fail without another execution turn. Also stop after two consecutive `PROPOSE_DONE`/`CONTINUE` gate results with the same reason and no change to executed-step or passed-assertion IDs: return `FAIL` when unresolved errors exist, otherwise `NEED_HUMAN`.

### 7.2. Deterministic Action-Risk Policy Engine (`policy_engine.py`)
Tracks each attempted action as exactly one of `never_dispatched`, `dispatched_outcome_confirmed`, or `dispatched_outcome_unknown`. The state is based on whether dispatch began and whether the browser/MCP outcome is known, not on the retry count.

| Risk Class | Examples | Recovery Policy |
| :--- | :--- | :--- |
| **Read-Only** | Verified safe same-origin/allowlisted `<a href>` navigation, search | Automatic retry permitted (max 3) after DOM refresh when the outcome is confirmed. |
| **Reversible UI Action** | Toggle filter, open dropdown, sort table | Retry only after verifying current UI state. |
| **State-Changing Action** | Submit form, create record, update profile | Verify outcome first; **never** retry if outcome is unknown. |
| **Destructive / Financial** | Delete record, process payment | Requires explicit transaction-safety hook or `NEED_HUMAN`. |

Unknown or ambiguous clicks default to `state_changing`, not `reversible_ui`. Explicit destructive cues take precedence over navigation metadata; explicit state-changing cues also take precedence over a safe-link classification. A click is eligible for `read_only` link risk only after a live pre-action check confirms an anchor `href` that resolves to HTTP(S) and is same-origin or uses a host in trusted `allowed_domains`. Empty and local `#` links are allowed. Non-HTTP(S) schemes and untrusted hosts are blocked before the click.

Automatic retry is always prohibited for `dispatched_outcome_unknown`, regardless of risk or error category. `never_dispatched` may be retried only when the classified error and risk permit it; `dispatched_outcome_confirmed` is eligible only under the retry rules for that risk. A timeout or transport failure after a browser action may have been sent is `dispatched_outcome_unknown`.

### 7.3. Defense-in-Depth Security & Sandboxing
* **Outside-the-LLM Boundary:** All URLs, tool names, element IDs, and `value_ref` keys are validated deterministically in `policy_engine.py`.
* **Navigation Protection:** Validate a discoverable anchor destination immediately before click, resolving relative URLs against the live current URL. Install a browser-side capture-phase guard against untrusted anchor destinations when supported; this is defense-in-depth, not a replacement for Python pre-click validation or post-navigation domain validation. The pinned MCP server's exposed API does not provide network request interception, so the page-side guard does not protect script-driven navigations or redirects.
* **Zero Secret Exposure:** Secrets are resolved locally via `value_ref`, never sent to the LLM, and redacted from logs, exceptions, and screenshots.
* **Sandboxed Script Execution:** Generated Python scripts are restricted to an AST import allowlist (`os`, `pytest`, `selenium.*`), validated statically, and executed in an isolated container (Gate 2) with non-production credentials.

---

## 8. 7-Stage Compiler Validation Pipeline

| Stage | Validation | What It Proves |
| :--- | :--- | :--- |
| **1** | **IR Schema Validation** | Typed IR is complete, unambiguous, and properly escaped. |
| **2** | **Template Rendering** | Jinja2 templates render without missing variables. |
| **3** | **Static & Security Check** | `ast.parse()` passes; AST imports match the strict allowlist. |
| **4** | **Collection Validation** | `pytest --collect-only` discovers tests cleanly. |
| **5** | **Runtime Validation** | Standalone `pytest` executes the browser workflow (LLM disconnected). |
| **6** | **Outcome Validation** | All business assertions pass against the live app. |
| **7** | **Repeatability & PR Review** | Repeated runs produce consistent results; human approves PR before CI merge. |

---

## 9. Two-Gate Implementation & Sign-Off Roadmap

### Gate 1: Controlled MVP (Build Now — 5 Phases)
1. **Phase 1:** Repository scaffold, trusted `config/settings.py`, and Pydantic v2 contracts (`tests/unit/test_models.py`).
2. **Phase 2:** `dom_distiller.js` (with `MutationObserver` & obstruction checks), `locator_engine.py`, `snapshot_manager.py` (`tests/unit/test_browser_intelligence.py`).
3. **Phase 3:** `SeleniumMCPClient` using `mcp==2.3.0` + `@angiejones/mcp-selenium@0.2.3` (`tests/unit/test_mcp_client.py` + `tests/integration/test_mcp_live.py`).
4. **Phase 4:** `policy_engine.py`, `verifier.py`, `retry_manager.py`, `completion_gate.py`, `action_logger.py`, `orchestrator.py` (`tests/unit/test_governance_and_orchestrator.py`).
5. **Phase 5:** `ir_builder.py`, Jinja2 templates, `compiler.py`, `validator.py`, `main.py`, and dual E2E suites (`tests/e2e/test_compiler_e2e.py` + `tests/e2e/test_full_workflow_e2e.py`).

**Gate 1 Acceptance Targets:** 10 core scenarios with $\ge 90\%$ workflow success, $100\%$ generated Python syntax validity, $0$ secret leaks, and $0$ duplicate non-idempotent actions.

### Gate 2: Production Hardening (Before Enterprise CI/CD Rollout)
* Containerized execution sandbox for generated `pytest` scripts + static security analysis.
* Open Shadow DOM & same-origin iframe locator contexts (`frame_context`, `shadow_host_chain`) with defined fallbacks for closed Shadow DOM.
* Automated test-data lifecycle hooks (seeding, ownership, teardown) and multi-session concurrency (Selenium Grid / browser workers).
* **Expanded 12-Category Production Evaluation Program** with repeated runs, cross-browser coverage (Chrome/Firefox), structured operational metrics, and confidence intervals.