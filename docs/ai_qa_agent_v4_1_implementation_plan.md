# Implementation Plan: Enterprise Integration & Production Hardening of AI QA Agent (v4.1)

**Document Type:** Full Architecture & Implementation Plan (Approved Architecture Spec)  
**Target Audience:** QA Automation Engineers, Framework Maintainers, AI Architects, Engineering Management  
**Baseline:** Gate 1 implementation (`<COMMIT_SHA>` on `main` — verified via clean `git status --short`, `git rev-parse --short HEAD`, and `.venv\Scripts\python.exe -m pytest -q` before Milestone 4.0a kickoff)  
**Engineering Objective:** Given a real testing requirement, enable the AI QA Agent to identify the correct existing automation components in our 1,000+ file Java Selenium repository, discover missing interactions across modern UI architectures, execute them safely under strict authorization boundaries, verify outcomes, generate maintainable native Java tests, and produce reviewable changes that our engineering team can confidently merge.

---

## 1. Executive Summary

Our Gate 1 AI QA Agent foundation already delivers low-token DOM distillation, MCP-driven Selenium execution, deterministic governance (policy, verification, retry, and completion gates), a typed intermediate representation (`TestWorkflowIR`), a deterministic Jinja2 compiler, and a local FastAPI Workbench.

**Deployment Model:** The FastAPI Workbench is designed strictly as a **local, single-developer CLI/desktop companion tool** (serialized per workstation via an in-process async lock and local SQLite), *not* a shared multi-tenant team server. All team-wide execution flows through our existing Git Pull Request and CI pipeline.

**Architectural Scope & Gate Discipline:** The core agent engine (discovery, orchestration, governance, and `TestWorkflowIR`) remains in **Python**, while the Milestone 4.0b native compiler backend targets our team's **Java Selenium** repository conventions. Milestone 4.0b will **not** begin until Milestone 4.0a passes its empirical reliability and security benchmark gates.

* **Milestone 4.0a (Core Reliability, Security & Multi-Layer Browser Hardening — Independent):** Freeze the baseline commit, strengthen orchestration and business-state reconciliation, enforce typed authorization with explicit human approval workflows and execution isolation, expand to 4-layer browser intelligence with a defined capability matrix, and establish staged empirical reliability and token-efficiency benchmarks.
* **Milestone 4.0b (Java Repository Integration — Triggered Only After 4.0a Gate Validation & Team Sign-Off):** Integrate directly with our 1,000+ file Java Selenium repository using an incremental `tree-sitter` + SQLite FTS5 indexer with relationship tracking and acceptance tests, an auto-seeded Verified Flow Registry, evidence-based locator deduplication, a language-neutral IR with a dedicated Java compiler backend, parser-aware unified `.patch` export, and a controlled team pilot.

---

## 2. Target End-to-End Architecture

Because Phases 1–4 of the current system (DOM distillation, MCP browser execution, governance, and `TestWorkflowIR`) are language-agnostic, we retain the core safety boundary—where the LLM proposes actions and deterministic Python code authorizes, executes, and verifies them—while cleanly separating workflow semantics from repository bindings and the Java compiler backend.

```text
[Team 1,000+ File Java Repo] ──(Incremental tree-sitter + Relations)──> [repo_index.sqlite (FTS5)]
                                                                               │
                                                ┌──────────────────────────────┴──────────────────────────────┐
                                                ▼ (Verified Flow Registry)                                    ▼ (Canonical Locators + Routes)
[Workflow Goal] ──> [Hardened Orchestrator] ──> [Verified Action Log] ──> [Language-Neutral TestWorkflowIR]
     │               │  ▲   ▲        ▲               ▲                     (Steps, Assertions, ContextHops,
     ▼               │  │   │        │               │ (Evidence-Based      Repo Bindings)
[Auth Matrix &]──────┘  │   │  [3-State Reconciler]  │  Deduplication)              │
[Human Approval]        │   │  (COMPLETED / NOT_EXEC │                              ▼
                        ▼   │   / UNKNOWN)           │                  [Java Selenium Compiler Backend]
                 [MCP Selenium] ──> [4-Layer Browser Intelligence]      (Parser-Aware Unified .patch
                 (3-Stage Isolated  (1. DOM  2. Accessibility Tree       + Native Build/Test Validator)
                  Execution)         3. ContextHops  4. Read-Only Vision)           │
                                                                                    ▼
                                                                         [Human PR Review & CI Merge]
```

---

## 3. Milestone 4.0a: Core Reliability, Security & Multi-Layer Browser Hardening

**Execution Sequence (Strict Gate Before Milestone 4.0b):**
1. Freeze and verify baseline commit (`main` SHA + clean working tree).
2. Orchestration hardening and 3-state business reconciliation.
3. Security boundaries, typed authorization matrix, explicit human approval workflow, and execution isolation.
4. Multi-layer browser intelligence (`ContextHop` + Accessibility Tree + Capability Matrix).
5. Visual fallback with fail-closed PII protection.
6. Staged reliability benchmarking (separate live-discovery vs. replay scorecards) and operational resilience.

---

### Workstream 1: Deterministic Orchestration & Business-State Reconciliation

#### What to Do
Eliminate mid-run hallucinations, stale-DOM aborts, and automatic duplicate business mutations while handling provider outages gracefully.

#### How to Do It
1. **Session-Pinned Model with Controlled Mid-Run Fallback (`src/orchestration/llm_client.py`):**
   * Keep a single pinned model with `temperature: 0.0` as the default (acknowledging that `temperature: 0.0` reduces but does not mathematically guarantee determinism across provider/browser variance).
   * On HTTP 429 rate limits, honor `Retry-After` waits and retry the pinned model first.
   * If the primary provider becomes unavailable mid-run after bounded retries, permit **controlled mid-run fallback** strictly under these conditions: the fallback uses the identical validated LLM contract, receives the complete current browser state and structured Action Ledger, operates under the exact same workflow authorization scope, replans only from the current verified state, passes identical deterministic policy checks, and logs the model transition in telemetry.
2. **Single State-Changing Action & Deterministic Batch Eligibility (`src/models/llm_contract.py`, `src/orchestration/orchestrator.py`):**
   * Cap `CLICK` and `SELECT` proposals to **one per turn**, followed by an immediate snapshot refresh.
   * Allow multi-field `FILL` batches only when a deterministic **batch eligibility check** passes: same verified form scope, no dependency between fields, no navigation or state transition between operations, every target uniquely identifiable, and pre-dispatch target revalidation. Split the batch automatically if any field mutates the availability or meaning of another.
3. **Token-Safe, Modal-Scoped Snapshots (`src/browser/snapshot_manager.py`):**
   * Upgrade rows to `ID|tag|label|[state]` (emitting non-default flags such as `[checked]`, `[selected]`, `[expanded]`, `[in-modal]`, `[required]`, `[disabled]`) with zero HTML or XPath leakage.
   * Keep default snapshots tight (**80–100 rows**) and expand the row budget dynamically only on retry turns.
   * When a `[role="dialog"]` / `aria-modal="true"` container is **visible in the viewport** (ignoring hidden/empty mounted SPA modal shells), filter strictly to modal elements, falling back to the full page on retry. Append a 1-line omitted-landmark summary.
4. **Structured Action Ledger (`src/orchestration/history_manager.py`):**
   * Pass a deterministic ledger across turns (`ACTION + target_label + item_context + URL/DOM state delta`).
5. **Three-State Business Reconciliation (`src/execution/retry_manager.py`, `src/execution/verifier.py`):**
   * When a state-changing action ends in `dispatched_outcome_unknown` (e.g., submit timeout), never assume absence of a banner means failure. Prioritize reconciliation signals in order: (1) unique transaction/record ID, (2) authorized backend/API state check where available, (3) updated target record list, (4) explicit confirmation message, (5) other observable UI evidence.
   * Classify into three explicit outcomes: **`CONFIRMED_COMPLETED`**, **`CONFIRMED_NOT_EXECUTED`**, or **`UNKNOWN`**. Authorize an automatic retry **only** on `CONFIRMED_NOT_EXECUTED` (and only when idempotency and authorization rules permit); otherwise record verified completion or escalate `UNKNOWN` to `NEED_HUMAN` (recognizing that no client-side system can guarantee absolute zero duplicates if an external backend exposes no observable state).

#### Expected Outcome
* Resilient, low-drift execution that survives provider outages cleanly without losing workflow state.
* Prevent automatic duplicate mutations through verified reconciliation and conservative retry policies.

---

### Workstream 2: Multi-Layer Browser Intelligence

#### What to Do
Upgrade discovery from flat document-level DOM scraping into a 4-layer browser intelligence stack with explicit capability boundaries across Shadow DOM, iframes, custom widgets, virtualized tables, and canvas controls.

#### How to Do It
1. **Four-Layer Discovery Strategy (`src/browser/dom_distiller.js`, `src/browser/mcp_client.py`, `src/browser/locator_engine.py`):**
   * **Layer 1 — DOM Intelligence:** Primary extraction of elements, attributes, labels, and structural relationships.
   * **Layer 2 — Accessibility Intelligence (First-Class Source):** Inspect roles, accessible names, states, and widget relationships (`combobox`, `listbox`, `option`, `aria-expanded`, `aria-controls`) via browser accessibility APIs / CDP-backed accessibility inspection where supported, with an explicit JS fallback.
   * **Layer 3 — Context Intelligence (`ContextHop`):** Model nested execution contexts explicitly in `src/models/ir.py`:
     ```python
     class ContextHop:
         type: Literal["iframe", "shadow"]
         locator: str
         strategy: Literal["css", "xpath"]
     ```
     * **Strict Selector Strategy for Shadow DOM:** Because W3C WebDriver / Selenium 4 `element.getShadowRoot()` rejects XPath with `InvalidArgumentException`, enforce **CSS-only selectors (`strategy="css"`)** for all `shadow` hops and targets inside a shadow root, traversed sequentially hop by hop.
     * Handle **same-origin iframes** via `iframe` hops (`switchTo().frame(...)`), and **cross-origin iframes** via driver-level frame switching and independent inspection inside the frame (subject to browser/OS security restrictions).
     * Handle **closed Shadow DOM** with graceful detection and fallback rather than claiming universal traversal.
     * Enforce frame availability checks, shadow-host visibility checks, stale-context recovery, and mandatory context reset after execution.
   * **Layer 4 — Gated Read-Only Visual Fallback (`src/orchestration/orchestrator.py`):**
     * Trigger visual fallback whenever: (a) the requested target cannot be matched confidently, (b) a relevant `<canvas>` or image-based control is detected, (c) a custom widget cannot be resolved via DOM/accessibility semantics, or (d) repeated deterministic discovery attempts fail.
     * Route through a strictly read-only vision helper without changing the pinned primary planning model (recognizing visual identification is heuristic and subject to resolution/rendering limits).
     * **Fail-Closed Privacy Rule:** Screenshot redaction must cover passwords, customer records, personal identifiers, financial data, and visible notifications. If redaction cannot confidently mask sensitive regions locally, **do not send the screenshot** to an external vision model—fail closed and escalate.

2. **Browser Discovery Capability Matrix (Acceptance Criteria Reference):**

| Capability | Expected Behavior & Support Boundary |
|---|---|
| **Open Shadow DOM** | **Supported** via sequential CSS-only `shadow` hops (`getShadowRoot().findElement(By.cssSelector(...))`). |
| **Closed Shadow DOM** | **Graceful fallback** (detected as inaccessible to `shadowRoot`; escalates to accessibility/visual fallback or `NEED_HUMAN`). |
| **Same-origin iframe** | **Supported** via `iframe` hops (`switchTo().frame(...)` + guaranteed `defaultContent()` reset). |
| **Cross-origin iframe** | **Driver-level switching and independent inspection**, subject to browser cross-origin security restrictions. |
| **Canvas controls** | **Visual fallback** (gated by fail-closed PII screenshot redaction). |
| **Virtualized tables** | **Incremental visible-row discovery and bounded scrolling** (only currently rendered rows are inspected per snapshot). |
| **Nested iframe + Shadow DOM** | **Context-chain traversal** (`ContextHop` sequence) with per-hop availability/visibility validation. |

#### Expected Outcome
* Clear, testable boundaries and W3C-compliant execution across modern SPAs, iframes, nested Shadow DOMs, and custom controls without inflating default token usage or leaking sensitive visual data.

---

### Workstream 3: Security Hardening & 3-Stage Execution Isolation

#### What to Do
Defend against indirect prompt injection using explicit authorization policies, define a concrete human approval protocol for sensitive/destructive actions, and enforce strict separation between static validation, execution isolation, and business authorization.

#### How to Do It
1. **Typed Authorization Matrix & Prompt-Injection Defense (`src/execution/policy_engine.py`, `src/models/workflow.py`):**
   * Isolate untrusted webpage content from trusted user instructions in prompt framing.
   * Replace simple destructive keyword lists with a **5-tier Authorization Matrix** evaluated against user intent, workflow-authorized operations, target element + surrounding context, actual action semantics, and resulting business-state change:
     * **Read-only:** Allow within workflow scope.
     * **Reversible UI action:** Allow within workflow scope.
     * **Ordinary state-changing:** Require explicit workflow authorization.
     * **Sensitive state-changing:** Require explicit authorization and optional human approval.
     * **Destructive / irreversible:** Require human approval (`NEED_HUMAN`) by default.
   * Enforce a **typed `allowed_mutations` schema** (operation, resource type, permitted scope, approval requirement) that webpage content can never modify or escalate. Add indirect prompt-injection regression tests in CI.
2. **Explicit Human-in-the-Loop Approval Mechanism (`src/orchestration/orchestrator.py`, `src/web/service.py`):**
   * When an action requires human approval, deterministic Python code enforces a strict pause-and-verify gate (the LLM can **never** approve its own proposed operation):
     1. **Pause workflow** immediately prior to dispatch.
     2. **Display proposed operation** (command type, risk classification, and parameters with secrets masked).
     3. **Display target and expected impact** (element label, page URL, context chain, and anticipated business-state mutation).
     4. **Obtain explicit developer/user approval** via CLI prompt or Workbench approval control.
     5. **Record approval identity and timestamp** in `WorkflowExecutionLog`.
     6. **Resume execution** only after deterministic policy verification confirms the signed approval record matches the exact pending action.
3. **Three-Stage Security Boundary (`src/web/service.py`, `src/compiler/validator.py`):**
   * Explicitly separate: (1) **Static Validation** (structural acceptability), (2) **Execution Isolation** (runtime access limits), and (3) **Business Authorization** (permitted browser actions).
   * **Automated Headless Replay / CI:** Run inside a restricted container with non-root execution, read-only base filesystem, temporary writable workspace, CPU/RAM/time/process limits, no host Docker socket, stripped environment variables, restricted credentials, and **explicit browser-level outbound network egress restrictions** (blocking private IPs, metadata endpoints, and non-allowlisted domains).
   * **Opt-In Local Headed Host Chrome:** Never treat AST-validated code as trusted. Require explicit local developer confirmation before launch and restrict the browser session strictly to the intended workflow and allowlisted domains.

#### Expected Outcome
* Ambiguous UI labels (e.g., `"Confirm"`, `"Save"`) cannot bypass authorization boundaries, and sensitive/destructive actions require auditable human sign-off.
* Generated code executes within clear, auditable isolation boundaries.

---

### Workstream 4: Staged Reliability Benchmarking & Operational Resilience

#### What to Do
Establish statistically meaningful reliability evidence across separate live-discovery and replay scorecards, measure comparative token/cost economics, and build operational resilience.

#### How to Do It
1. **Two-Stage Empirical Benchmark (`tests/benchmark/`):**
   * **Stage A — Development Benchmark (Mandatory Exit Gate Before Milestone 4.0b):** 10–20 scenarios × 5 repeated live-discovery runs across controlled environments covering diverse DOM structures and interaction patterns (login, failed login, search, filtering, pagination, cart updates, multi-page flows, form validation, session expiry, unexpected popups).
   * **Stage B — Pre-Production Benchmark (Gate for Broad Rollout):** 30–50 scenarios executed with **20× repetitions on compiled 0-token replays** paired with a **targeted live-discovery subset** covering injected transient faults, varied viewports, and session-expiry recovery—keeping API quota and wall-clock time predictable.
   * Report **per-scenario success** and confidence intervals, distinguishing first-attempt success, eventual success after recovery, and success requiring human intervention.
2. **Three Separate Benchmark Scorecards & Release Gates:**
   * Maintain distinct scorecards rather than blending replay runs into live-discovery numbers:
     * **Scorecard 1 — Live Agent Discovery & Execution Reliability:** Task Success Rate, First-Attempt Success Rate, Wrong-Target Action Rate, Recovery Success Rate, Human Intervention Rate, Screenshot Fallback Frequency, Context Traversal Failure Rate.
     * **Scorecard 2 — Generated Script Replay Reliability:** Reproducibility Rate across 20× runs, Generated Test Maintenance Rate, Flakiness Attribution.
     * **Scorecard 3 — Security & Authorization Reliability:** False Completion Rate (**release gate: 0 observed**), Unauthorized Mutation Rate (**release gate: 0 observed**), Duplicate Mutation Rate, Prompt-Injection Block Rate.
   * Require **per-scenario minimum pass thresholds** in addition to aggregate pass rates.
   * Benchmark **Cost per Successful Workflow** ($\frac{\text{Total workflow cost}}{\text{Verified successful workflows}}$) across three baselines: (1) Raw HTML + LLM, (2) Compact DOM + LLM, and (3) Compact DOM + deterministic reuse / 0-token CI replay (accounting for CI execution cost separately).
3. **Operational Resilience Foundations:**
   * **Session & Browser Lifecycle:** Handle session expiration/cookie loss recovery, browser crashes, and guaranteed orphaned-process cleanup.
   * **Dynamic Test Data & Flakiness Attribution:** Enforce test-data isolation/cleanup between repeated runs and separate application instability from agent failures in reports.
   * **Observability:** Emit structured end-to-end traces linking LLM decisions, policy checks, human approvals, browser actions, and verification outcomes.

#### Expected Outcome
* Objective, separated empirical evidence proving live-discovery stability, replay durability, security compliance, and cost-per-success advantage before starting Milestone 4.0b.

---

## 4. Milestone 4.0b: Java Repository Integration (Triggered Only After 4.0a Gate Validation & Team Sign-Off)

**Execution Sequence:**
1. Java repository indexing + indexer acceptance test suite.
2. Auto-seeded Verified Flow Registry.
3. Language-neutral IR enhancements.
4. Evidence-based locator deduplication.
5. Java Selenium native compiler backend (adapted to inspected repo conventions).
6. Parser-aware unified patch generation.
7. QA engineer pilot and PR acceptance evaluation.

---

### Workstream 5: Incremental Java Repository Indexer & Relationship Graph

#### What to Do
Index our 1,000+ file Java Selenium repository incrementally—capturing rich method metadata and Page Object relationships—and verify index accuracy with a dedicated acceptance test suite before enabling reuse.

#### How to Do It
1. **Java Incremental `tree-sitter` Indexer (`src/indexing/repo_indexer.py`):**
   * Keep the parser interface pluggable, and implement **`tree-sitter-java`** for our team's Java Selenium repository.
   * Persist into `repo_index.sqlite` with explicit **index versioning**, **branch/commit SHA tracking**, and **source file hashes**—cleanly handling deleted files, renamed files, branch switches, and parser errors so stale entries never cause wrong reuse.
   * **Rich Method Records:** Index `flow_id`, method signature, owning class, purpose, required parameters, preconditions, postconditions, dependencies, side effects, and required authentication state.
   * **Repository Relationship Graph:** Extract direct relationships via `tree-sitter-java`—class inheritance (`extends BasePage`), imports, shared components, method calls, and page-to-page navigation (e.g., `LoginPage.login() -> DashboardPage`).
2. **Deterministic Multi-Signal Retrieval (`src/indexing/repo_retriever.py`):**
   * Rank candidate helpers using: (1) URL/route compatibility, (2) Page/component ownership, (3) method/class names, (4) parameter compatibility, (5) SQLite **FTS5 (BM25)** textual relevance, (6) dependency/setup requirements, and (7) usage frequency (`call_count`) strictly as a **minor tie-breaker**.
   * Use the index for deterministic retrieval first; send only selected registered flow metadata to the LLM when necessary.
3. **Repository Indexing Acceptance Tests (`tests/unit/test_repo_indexer.py`):**
   * Validate indexer accuracy and resilience against real-world Java repository edge cases:
     * Renamed Page Objects and moved files
     * Overloaded Java methods (`login(user, pass)` vs. `login(user, pass, tenant)`)
     * Inherited locators from `BasePage` / parent classes
     * Parameterized XPath expressions and dynamic locators using `String.format(...)`
     * Shared UI components composed across multiple Page Objects
     * Stale index entries after branch switches (`git checkout`)
     * Missing or malformed Java source files (graceful error logging without corrupting `repo_index.sqlite`)

#### Expected Outcome
* Verified, drift-safe repository awareness across 1,000+ Java files that accurately models Page Object relationships and avoids stale or malformed reuse.

---

### Workstream 6: Auto-Seeded Verified Flow Registry (Tier 1 First; Tier 2 Postponed)

#### What to Do
Reuse existing team automation helpers safely without inferring business equivalence from raw locator sequences, while eliminating manual JSON authoring friction for maintainers.

#### How to Do It
1. **Auto-Seeded, Human-Verified Flow Registry (`config/flow_registry.json`):**
   * Have `repo_indexer.py` automatically emit unverified draft records (`"verified": false`) from indexed Java method signatures and Javadoc comments, so QA maintainers only need to review and flip `"verified": true` on the initial 5–10 core setup flows:
     ```json
     {
       "flow_id": "standard_login",
       "method": "LoginPage.login",
       "preconditions": ["login_page_visible"],
       "inputs": ["username", "password"],
       "postconditions": ["dashboard_visible"],
       "side_effects": ["authenticated_session_created"],
       "verified": true
     }
     ```
   * The IR builder reuses a registered flow **only** when `"verified": true` and its preconditions, inputs, postconditions, and side effects match the requested workflow—preventing silent mismatches with hidden tenant/role/redirect logic.
2. **Defer Tier 2 Runtime Execution Until Pilot Evidence:**
   * Ship **Tier 1 (compile-time reuse via Verified Flow Registry)** exclusively in Milestone 4.0b.
   * Postpone Tier 2 live runtime execution (CDP or native runner adapter) until the Tier 1 pilot proves specific setup flows genuinely cannot be handled otherwise. If later required, prefer a controlled native runner adapter with explicit lifecycle isolation rather than casually exposing Chrome's remote debugging interface.

#### Expected Outcome
* Fast maintainer onboarding with high-precision reuse of existing Java helpers and zero brittle cross-language IPC maintenance in v4.0b.

---

### Workstream 7: Language-Neutral IR, Evidence-Based Deduplication & Java Compiler Backend

#### What to Do
Keep `TestWorkflowIR` strictly language-neutral, deduplicate locators using evidence-based confidence tiers, and generate reviewable, parser-aware Java patches adapted to our repository's actual build, test runner, and lifecycle conventions.

#### How to Do It
1. **Language-Neutral `TestWorkflowIR` (`src/models/ir.py`):**
   * Strictly separate workflow semantics, browser target identity, `ContextHop` execution context, assertions, repository bindings, and compiler-specific backend details so the IR never embeds Java- or Python-specific syntax.
2. **Four-Layer Evidence-Based Locator Deduplication (`src/browser/dom_distiller.js`, `src/compiler/ir_builder.py`):**
   * Replace binary equivalence assumptions with a confidence hierarchy:
     * **Layer 1 (Very High, State-Specific):** Live DOM-node identity (`existingEl === targetEl`) evaluated in the identical frame/shadow context.
     * **Layer 2 (High, Requires Validation):** Semantic equivalence using tag, role, accessible name, and surrounding context.
     * **Layer 3 (Candidate Match Only):** Static locator canonicalization (`By.id("x")` ↔ `//*[@id='x']`, normalized quotes/whitespace).
     * **Layer 4 (Structural Classification Only):** URL route and Page Object ownership.
   * Never auto-reuse a locator based solely on string similarity.
3. **Java Selenium Native Compiler Backend (`templates/java/`, `src/compiler/java_backend.py`):**
   * Keep the core engine in Python while implementing a dedicated **Java compiler backend** adapted directly to our inspected repository conventions—**without assuming TestNG or Maven** until repository inspection confirms:
     * Exact test runner annotations & lifecycle (`TestNG` vs. `JUnit 4/5`)
     * Build tool configuration (`Maven` vs. `Gradle`)
     * `BaseTest` inheritance and WebDriver acquisition/cleanup lifecycle
     * Assertion library (`TestNG Assert`, `JUnit Assertions`, or `AssertJ`)
     * Locator conventions (`@FindBy`, `By.xpath`, `By.cssSelector`, or custom wrapper methods) and code formatter rules
   * **Context-Chain Compilation:** Compile `iframe` hops to `driver.switchTo().frame(...)` (with guaranteed `defaultContent()` reset) and `shadow` hops strictly to sequential `getShadowRoot().findElement(By.cssSelector(...))` calls—never emitting XPath inside a shadow root. Embed locator stability metadata and failure diagnostics.
4. **Safe 5-Stage Parser-Aware Patching Workflow (`src/compiler/patcher.py`, `src/compiler/validator.py`):**
   * Default to **unified `.patch` export** (with direct repository modification strictly opt-in):
     1. Generate new Page Objects/tests and a unified `.patch` file.
     2. Verify the target file's SHA hash against the current repo state (abort and regenerate if the file changed since indexing).
     3. Use a **Java-aware parser (`tree-sitter-java`)** (not fragile closing-brace text insertion) to locate the exact class, imports, and insertion point, avoiding nested-class or naming collisions.
     4. Apply an idempotent patch into a reviewable diff.
     5. Run the full native validation pipeline: **Patch Integrity → Formatting & Native Compilation → Test Discovery → Execution in Approved Environment → Outcome Verification → Human PR Review**.

#### Expected Outcome
* Safe, reviewable diffs that protect existing Java Page Objects from corruption, compile cleanly for Shadow DOM/iframe targets, and conform verbatim to our team's inspected Java framework conventions.

---

### Workstream 8: Local Workbench & Team Pilot

#### What to Do
Add repository-aware traceability and patch preview to the local single-developer Workbench, and evaluate real team acceptance during a controlled pilot.

#### How to Do It
1. **Workbench Enhancements (`src/web/service.py`, `src/web/static/`):**
   * Track and display repository branch, commit SHA, index version, and source file hashes for every run.
   * Provide a side-by-side **patch preview with explicit developer approval** before exporting a unified `.patch` file or local feature branch, paired with reproducible execution records.
2. **Pilot Acceptance Scorecard (2–3 QA Engineers on Real Sprint Tickets):**
   * Measure actual engineering adoption and quality:
     * **PR Acceptance Rate** & **Manual Changes per Generated PR**
     * **Reuse Precision** ($\frac{\text{Correctly reused existing components}}{\text{All reused existing components}}$)
     * **Compilation & Test Execution Success Rate**
     * **Duplicate Static/DOM-Equivalent Locator Rate**
     * **Time Saved per Automation Task** & **Defects Introduced by Generated Changes**

#### Expected Outcome
* Verified proof that generated Java tests are not only syntactically valid, but genuinely maintainable, high-precision, and ready for team engineers to merge.

---

## 5. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| **Indirect prompt injection via page content** | Isolate untrusted page data, enforce the 5-tier Authorization Matrix with typed `allowed_mutations`, pause for auditable human approval on destructive actions, and run injection regression tests in CI. |
| **Duplicate business mutations on submit timeouts** | Run 3-state reconciliation (`CONFIRMED_COMPLETED`, `CONFIRMED_NOT_EXECUTED`, `UNKNOWN`) using transaction/record IDs; auto-retry only on `CONFIRMED_NOT_EXECUTED` to prevent automatic duplicates. |
| **Shadow DOM, cross-origin iframes, or canvas controls** | Enforce the Browser Discovery Capability Matrix with typed `ContextHop` chains (CSS-only inside shadow roots), driver-level cross-origin frame switching, graceful closed-shadow fallback, and fail-closed PII-redacted vision fallback. |
| **Unsandboxed code execution or browser egress** | Enforce 3-stage security (static validation, non-root container + browser network egress restrictions for automated replay, explicit developer confirmation for local headed Chrome). |
| **Incorrect reuse of helpers with hidden side effects** | Use an auto-seeded, human-verified Flow Registry matching preconditions, inputs, postconditions, and side effects—never raw locator-sequence collapsing. |
| **Corrupting existing Java Page Objects or repo drift** | Default to `tree-sitter-java` parser-aware unified `.patch` export with source-file SHA hash verification; abort and regenerate on repository drift. |
| **Overstating locator equivalence** | Apply the 4-layer evidence-based confidence hierarchy; never auto-reuse on string similarity alone. |
| **Secret / credential leakage** | Enforce `value_ref` environment-variable references; fail closed on unredactable screenshots; never embed secrets in logs or generated code. |

---

## 6. Team & Architect Decisions Needed (Before Milestone 4.0b Sign-Off)

1. **Baseline Commit Pinning:** Stamp the exact `main` commit SHA and passing test count before kicking off Milestone 4.0a.
2. **Inspected Java Repository Conventions:** Confirm the exact Java version, test framework (`TestNG` vs. `JUnit`), build tool (`Maven` vs. `Gradle`), code formatter, `BaseTest` class, WebDriver lifecycle, and assertion/locator conventions from repository inspection.
3. **Initial Verified Flow Registry:** Review the auto-seeded drafts and flip `"verified": true` on the first 5–10 core reusable helpers (e.g., login, navigation, data setup)—plus specify any legacy folders the indexer should ignore.
4. **Dynamic Locators & Test Data Factories:** Clarify how heavily the repo relies on parameterized locators (`String.format(...)`) and test-data factories so we can scope deduplication and test-data cleanup accurately.
5. **Security & Environment Governance:** Confirm approved internal LLM endpoints, container/network egress policies for automated replay, and PII redaction rules for gated visual fallback.
6. **Pilot Sprint Scenarios:** Select the real sprint tickets for the Milestone 4.0b team pilot.