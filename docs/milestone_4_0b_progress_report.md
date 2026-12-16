# Milestone 4.0b Progress & Technical Status Report (Slices 1–2)

### 1. Executive Snapshot & Verified Git Metadata

- **Repository Branch:** `feat/v4-0b-java-repo-integration`
- **Verified `HEAD` Commit SHA:** `1dadbdb42a9d4d7e28c25e4bd4eb3762fce8ec2d`
- **Milestone 4.0a Merge Baseline (`main`):** `9242e0f` (`merge: Milestone 4.0a core hardening, 4-layer browser intelligence, and two-stage benchmarks (258 passed)`)
- **Milestone 4.0b Commit History (`9242e0f..1dadbdb`):**
  - `1dadbdb` — `feat(4.0b): slice 2 auto-seeded human-verified flow registry, rebinding, and hardened IR reuse`
  - `b7a208e` — `fix(4.0b): harden slice 1 java parser, unstaged rename IDF, and conjunctive class retrieval`
  - `6409f2e` — `feat(4.0b): slice 1 incremental tree-sitter-java and SQLite FTS5 repository indexer`

- **Scope Status:**
  - **Completed & Hardened (Milestone 4.0b, Slices 1–2):**
    - Slice 1 (`6409f2e`, `b7a208e`): Workstream 5 — Incremental `tree-sitter-java` + SQLite FTS5 Repository Indexer (`repo_index.sqlite`) and bounded multi-signal `RepoRetriever`.
    - Slice 2 (`1dadbdb`): Workstream 6 — Auto-Seeded, Human-Verified Flow Registry (`config/flow_registry.json`), explicit `rebind_flow()`, immutable & provenance-validated audit history, Tier 1 compile-time `IRBuilder` metadata binding, and CLI `--seed-registry`.
  - **Planned (Remaining in Milestone 4.0b):**
    - Slice 3: Workstream 7 (Part 1) — Four-layer evidence-based locator deduplication (`dom_distiller.js`, `IRBuilder`).
    - Slice 4: Workstream 7 (Part 2) & Workstream 8 — Native Java Selenium compiler backend (`templates/java/`, `src/compiler/java_backend.py`), `tree-sitter-java` parser-aware `.patch` export (`src/compiler/patcher.py`) with SHA drift verification, and Workbench repository traceability UI.

- **Protected Boundaries & Zero-Regression Status:**
  - Verified via `git diff 9242e0f..1dadbdb -- config/settings.py config/locator_rules.json src/models/action_log.py`: **empty diff (completely untouched)**.
  - Verified via `git diff 9242e0f..1dadbdb -- requirements.txt`: **only** `tree-sitter==0.27.0` and `tree-sitter-java==0.23.5` were added (approved for Slice 1); Python Selenium execution, `TokenTelemetry` (4 integer fields), `Orchestrator`, `PolicyEngine`, and all `templates/*.j2` remain unchanged.

- **Test Suite Status (`1dadbdb`):**
  - **Pytest Inventory Collected:** **305 total tests** (**299 non-integration** tests + **6 `@pytest.mark.integration`** tests: 4 Stage A benchmark integration tests + 2 live MCP tests).
  - **Slice 1–2 New Unit Suites:** `tests/unit/test_repo_indexer.py` (**22 tests** collected) and `tests/unit/test_flow_registry.py` (**25 tests** collected).
  - **Non-Integration Suite Attribution:**
    - **Unrestricted local Windows run (`pytest -m "not integration" -v`):** **`299 passed, 6 deselected`** *(user-reported local verification; confirms zero regressions to Milestone 4.0a)*.
    - **Offline sandbox run in this inspection session (`pytest -m "not integration" -v`):** **`297 passed, 1 skipped, 1 failed, 6 deselected`** in `170.73s` (`tests/unit/test_web_workbench.py::test_file_endpoint_rejects_symlink_escape` skipped due to unprivileged symlink creation, and `tests/e2e/test_full_workflow_e2e.py::test_real_full_workflow_and_standalone_compilation` failed only because the offline sandbox blocks `npx -y @angiejones/mcp-selenium@0.2.3` network access to `registry.npmjs.org`).
  - **Diff Hygiene (`git diff --check`):** clean (`0` errors on working tree `1dadbdb`).

---

### 2. Milestone 4.0b Slice Status Table

| Slice | Workstream Target | Commit(s) | Scope Delivered / Planned | Status |
|---|---|---|---|---|
| **Slice 1** | Workstream 5 | `6409f2e`, `b7a208e` | Incremental `tree-sitter-java==0.23.5` (`tree-sitter==0.27.0`) + SQLite FTS5 (`SCHEMA_VERSION="3"`) indexer (`RepoIndexer`), layout/module/root derivation, atomic per-file transactions, `build_state` recovery, Git + SHA-256 + clean-file IDF unstaged rename detection, and bounded `RepoRetriever` (22 unit tests) | **Complete & Hardened** |
| **Slice 2** | Workstream 6 | `1dadbdb` | `config/flow_registry.json` schema (`FlowRegistryEntry`, `FlowApprovalAuditEntry`, `FlowRegistryDocument`), atomic `fsync`/`os.replace` store with optimistic SHA-256 concurrency & `_AuditTransitionGrant` provenance, clean-index seeding, one-way stale drift ratchet, `rebind_flow()` ordered-subsequence history merge, `IRBuilder` Tier 1 metadata binding with scoped outcome negation detection, and `main.py index --seed-registry` (25 unit tests) | **Complete & Hardened** |
| **Slice 3** | Workstream 7 (Dedup) | — | Four-layer evidence-based locator deduplication (live DOM node identity, semantic equivalence, static locator canonicalization, route/page ownership) without fragile string-similarity reuse | **Planned** |
| **Slice 4** | Workstream 7 (Java/Patch) & 8 | — | Inspected-repo native Java Selenium compiler backend (`templates/java/`, `java_backend.py`), `tree-sitter-java` parser-aware unified `.patch` exporter with SHA drift check, and Workbench patch preview / trace links | **Planned** |

---

### 3. Key Engineering & Trust-Lifecycle Deliverables (Slices 1–2)

- **Slice 1 — Incremental `tree-sitter-java` + SQLite FTS5 Indexer (`src/indexing/`):**
  - **Fail-Closed Parse & Crash Safety:** `RepoIndexer` tracks `last_parsed_sha` (last clean AST commit) separately from `latest_attempted_sha`, preserving last-known-good snapshots when a edited or renamed file contains syntax errors. Each file commits in its own atomic relational + FTS5 transaction (`BEGIN IMMEDIATE`), and `build_state = 'in_progress'` flags interrupted runs for safe recovery.
  - **Complete Java Selenium AST Extraction:** Extracts packages, nested class FQCNs (`Outer.Inner`), `extends`/`implements`/composition/call relations, `@FindBy` plus grouped `@FindBys` (AND) and `@FindAll` (OR) locators, `By.*` locators inside both methods and constructors, string-constant strategy cues (`LOGIN_ID` → `id`), parameterized `String.format(...)` templates, cross-file constant resolution (clearing stale resolutions when constants disappear), and receiver-scoped `call_count` tracking.
  - **Multi-Module Identity & Conservative Rename Detection:** `derive_module_and_source_root()` and `format_flow_id()` distinguish duplicate FQCNs across Maven/Gradle/custom modules while keeping single-module and root-level package (`com/acme/...`) flow IDs clean and unprefixed. Unstaged filesystem renames require clean-file-only IDF rarity weighting and multi-signal structural overlap (never treating directory/package proximity or a single generic method like `save()` as proof).
  - **Bounded Low-Token Retrieval:** `RepoRetriever` uses `sanitize_fts5_query()` for punctuation-safe FTS5 queries, deterministic keyset pagination beyond 500 candidates on route/page hints, 7-signal reranking, and conjunctive `module_root` + `source_root` filtering that explicitly reports ambiguity instead of guessing.

- **Slice 2 — Auto-Seeded, Human-Verified Flow Registry & IR Binding Trust Lifecycle:**
  - **Evidence-Based Seeding Without Hallucination:** `FlowRegistryManager.seed_from_index()` imports draft (`verified=False`) records strictly from cleanly parsed `repo_index.sqlite` methods (`parse_status='ok' AND latest_attempted_sha=last_parsed_sha`), gracefully skipping individual malformed JSON evidence rows without aborting seeding and never inventing missing preconditions/postconditions/side effects.
  - **One-Way Stale Drift Ratchet & Explicit Re-Verification:** Any file SHA-256, signature, path, FQCN, module/source-root change, or deletion/syntax-error sets `stale=True`. Once `stale=True`, subsequent `seed_from_index()` rebuilds never auto-clear `stale`; only an explicit human `verify_flow()` call confirming all 5 contract fields (`preconditions`, `inputs`, `postconditions`, `side_effects`, `required_auth_state`) from a valid non-AI/non-system `verified_by` approver can clear `stale`.
  - **Old-Identity Preservation & Provenance-Checked Rebinding (`rebind_flow`):** Rebinding a stale verified flow preserves the original `(verified=True, stale=True)` entry verbatim, links the new entry via `rebound_from_flow_id`, rejects target histories with unestablished/fabricated timestamps or actions, conflicting historical snapshot fields, duplicates, or altered ordering, and emits merged `approval_history` in authoritative chronological order (`(event_1, event_2, rebound_from)`).
  - **Application-Level Audit Provenance & Atomic Persistence:** `FlowRegistryEntry` blocks `model_copy(update={"approval_history": ...})` mutations and direct `with_appended_audit()` calls outside `verify_flow()` / `rebind_flow()`. `FlowRegistryStore.save()` enforces optimistic SHA-256 concurrency, atomic `fsync` + `os.replace()` writes, and `_AuditTransitionGrant` + `_validate_appended_audit_provenance()` validation.
  - **Hardened Tier 1 `IRBuilder` Reuse Hook:** `IRBuilder.build(..., flow_registry=..., flow_criteria=...)` attaches read-only `IRReusedFlow` (`binding_mode="compile_time_metadata"`, `executable=False`, strict 64-char lowercase hex `source_sha256`) only after verifying route/domain consistency (covering `workflow.steps`), strict one-to-one execution-step input matching (without fabricating duplicate slots from combined step text), and outcome-aware + clause-scoped negation postcondition matching.

---

### 4. Protected Boundaries Confirmation

| Protected Surface | Status (`9242e0f..1dadbdb`) | Verification Basis |
|---|---|---|
| `config/settings.py` | **Untouched** | `git diff 9242e0f..1dadbdb -- config/settings.py` empty |
| `config/locator_rules.json` | **Untouched** | `git diff 9242e0f..1dadbdb -- config/locator_rules.json` empty |
| `src/models/action_log.py` (`TokenTelemetry`) | **Untouched** | Strictly 4 integer fields (`input_tokens`, `output_tokens`, `llm_calls`, `retry_tokens`) preserved |
| `templates/*.j2` & Python `Compiler` output | **Untouched** | Existing Python Playwright/Selenium generation & 0-token replay unchanged (`23/23` in `test_compiler_and_validator.py`) |
| `requirements.txt` | **Pinned AST parser only** | Added only `tree-sitter==0.27.0` and `tree-sitter-java==0.23.5` (approved Slice 1 dependencies) |

---

### 5. Known Limitations & Next Steps

- **Heuristic Module / Source-Root Derivation:** `derive_module_and_source_root()` infers `module_root` and `source_root` from repository-relative directory conventions (`src/main/java`, `src/test/java`, reverse-DNS package paths) rather than parsing Maven `pom.xml` or Gradle `build.gradle` build descriptors. Non-standard multi-module directory layouts outside those conventions may require explicit `module_root` / `source_root` filters at retrieval time.
- **Tier 2 Cross-Language Runtime Execution Deferred:** Per Milestone 4.0b scope, `IRReusedFlow` is strictly compile-time metadata (`executable=False`). No JVM subprocess runner, CDP bridge, or live Java helper invocation is implemented in Slices 1–2.
- **Application-Level Audit Provenance Boundary:** `_AuditTransitionGrant`, `model_copy()` guards, and `FlowRegistryStore.save()` prevent accidental or unauthenticated Python API mutations, not direct filesystem edits to `config/flow_registry.json` (since no external cryptographic signing or HSM/OS lock is used).
- **Deterministic Postcondition Negation Scope:** `_postcondition_supported_by_texts()` uses deterministic clause splitting, enumerated verb-form tables, and preposition scope (`with`/`without`) rather than full NLP parsing, intentionally failing closed on unrecognized phrasing rather than risking false completion reuse.

**Next Steps:**
1. Implement **Milestone 4.0b — Slice 3:** Four-layer evidence-based locator deduplication across `src/browser/dom_distiller.js` and `src/compiler/ir_builder.py`.
2. Implement **Milestone 4.0b — Slice 4:** Inspect target Java repository build/test/BaseTest conventions, implement the native Java Selenium compiler backend (`templates/java/`, `src/compiler/java_backend.py`) and `tree-sitter-java` parser-aware `.patch` exporter (`src/compiler/patcher.py`), and run the team QA pilot.
