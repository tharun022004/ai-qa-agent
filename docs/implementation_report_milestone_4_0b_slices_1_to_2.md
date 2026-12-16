# Implementation Report: AI QA Agent — Milestone 4.0b (Slices 1–2)

**Prepared:** 2026-12-17
**Project:** Low-Token AI Automation Script Generator
**Specification:** [Implementation Plan v4.1](./ai_qa_agent_v4_1_implementation_plan.md)
**Prior baseline reports:** [Phases 1–5 Report](./implementation_report_phase_1_to_5.md) and [Milestone 4.0a Report](./implementation_report_milestone_4_0a_slices_1_to_4.md)
**Repository guidance:** [AGENTS.md](../AGENTS.md) and [Copilot instructions](../.github/copilot-instructions.md)
**Branch & verified `HEAD` SHA:** `feat/v4-0b-java-repo-integration` (`1dadbdb42a9d4d7e28c25e4bd4eb3762fce8ec2d`, branched from `main` merge `9242e0f`)
**Status:** Milestone 4.0b Slices 1–2 (Workstreams 5 and 6) are complete, hardened, and committed on `feat/v4-0b-java-repo-integration`. Slices 3–4 (4-layer evidence-based locator deduplication, native Java Selenium compiler backend, parser-aware `.patch` export, and Workbench traceability) remain planned next.

## 1. Executive summary

Building on the merged Milestone 4.0a baseline (`9242e0f`), Milestone 4.0b Slices 1–2 deliver deterministic Java Selenium repository intelligence and a human-governed Tier 1 flow reuse contract without modifying protected runtime configuration or breaking existing Python Selenium generation:

- **Slice 1 (`6409f2e`, `b7a208e` — Workstream 5):** Pluggable AST parser protocol paired with `TreeSitterJavaParser` (`tree-sitter==0.27.0`, `tree-sitter-java==0.23.5`), SQLite `SCHEMA_VERSION = "3"` relational + FTS5 storage (`repo_index.sqlite`), atomic per-file transactions with `build_state` crash recovery, `last_parsed_sha` vs. `latest_attempted_sha` fail-closed staleness preservation, Git + SHA-256 + clean-file IDF unstaged rename detection, cross-file constant resolution, receiver-scoped `call_count` tracking, and bounded multi-signal `RepoRetriever`.
- **Slice 2 (`1dadbdb` — Workstream 6):** Auto-seeded, human-verified Flow Registry ([config/flow_registry.json](../config/flow_registry.json)) backed by [flow_registry.py](../src/indexing/flow_registry.py), atomic `fsync` + `os.replace` writes with optimistic SHA-256 concurrency, one-way stale drift invalidation, explicit human contract reconfirmation, ordered-subsequence provenance validation in `rebind_flow()`, hardened Tier 1 `IRBuilder` compile-time metadata binding (`IRReusedFlow`, `executable=False`), and `main.py index --seed-registry`.

All core boundaries remain intact: `config/settings.py`, `config/locator_rules.json`, `src/models/action_log.py` (`TokenTelemetry` stays 4 integer fields), and `templates/*.j2` are completely untouched. Across the repository (`305` total collected tests: `299` non-integration, `6` integration), Slice 1 adds `22` unit tests in [test_repo_indexer.py](../tests/unit/test_repo_indexer.py) and Slice 2 adds `25` unit tests in [test_flow_registry.py](../tests/unit/test_flow_registry.py). Unrestricted local verification reports **299 passed, 6 deselected** *(user-reported)*; an offline sandbox run in this inspection session observed **297 passed, 1 skipped, 1 failed (offline npm `ENOTFOUND` in `test_real_full_workflow_and_standalone_compilation`), 6 deselected**.

## 2. Scope and implementation status

| Slice / Workstream | Commit(s) | Scope delivered | Status |
|---|---|---|---|
| Baseline Pin | `9242e0f` | Milestone 4.0a merged (Slices 1–4 + Workstream 4 Stage A live Chrome & benchmark harness) | Complete |
| Slice 1 (Workstream 5) | `6409f2e`, `b7a208e` | `tree-sitter-java` AST extractor, SQLite FTS5 `SCHEMA_VERSION = "3"` incremental indexer, crash recovery, conservative unstaged rename IDF matching, and `RepoRetriever` (`22` unit tests) | Complete & Hardened |
| Slice 2 (Workstream 6) | `1dadbdb` | `config/flow_registry.json` schema, atomic store + `_AuditTransitionGrant` provenance, clean-index seeding, one-way stale ratchet, explicit `rebind_flow()`, `IRBuilder` Tier 1 metadata binding + scoped negation checks, `--seed-registry` CLI (`25` unit tests) | Complete & Hardened |
| Slice 3 (Workstream 7, Part 1) | — | Four-layer evidence-based locator deduplication (`dom_distiller.js` + `IRBuilder`) | Planned |
| Slice 4 (Workstream 7, Part 2 & WS 8) | — | Inspected Java Selenium compiler backend (`templates/java/`, `java_backend.py`), `tree-sitter-java` parser-aware `.patch` export with SHA drift check, and Workbench traceability | Planned |

Out of scope for Slices 1–2: Tier 2 cross-language runtime Java execution (`IRReusedFlow.executable` remains `False`), `pom.xml`/`build.gradle` build-file parsing (module/source roots are derived from path/package layout conventions), static/live DOM locator deduplication (Slice 3), and Java code/patch generation (Slice 4).

## 3. Architecture and end-to-end flow

1. **Incremental AST Indexing (`RepoIndexer.index()`):** Scans `.java` files excluding `DEFAULT_IGNORE_DIRS`, records `build_state = 'in_progress'`, checks Git `HEAD`/branch context, resolves renames via pending recovery -> Git rename diff -> unique SHA-256 -> clean-file IDF multi-signal matching (`_detect_unstaged_renames()`), purges only truly deleted files, and commits each clean parse inside an atomic relational + FTS5 transaction (`_upsert_file_atomic()`). Files with syntax errors preserve their prior valid snapshot (`last_parsed_sha`) while updating `latest_attempted_sha` and `parse_status`.
2. **Cross-File Resolution (`_resolve_cross_file_constants_and_calls()`):** Re-evaluates constant references from persisted `raw_expression` values across `constants` tables, clearing stale resolved values in `locators` and `locators_fts` if constants are deleted/renamed, and computes receiver-scoped `call_count` without letting unrelated `driver.*` calls inflate Page Object methods.
3. **Bounded Repository Retrieval (`RepoRetriever`):** Executes punctuation-safe `sanitize_fts5_query()` FTS5 searches unioned with deterministic keyset-paginated route/page/name candidates (`page_size = 500`), scores candidates across 7 deterministic signals, filters by fresh/stale status, and resolves classes with conjunctive `module_root` + `source_root` disambiguation (`"resolved" | "ambiguous" | "not_found"`).
4. **Registry Auto-Seeding & Drift Detection (`FlowRegistryManager.seed_from_index()`):** Queries only cleanly indexed non-constructor methods (`parse_status = 'ok' AND latest_attempted_sha = last_parsed_sha`), validates per-row JSON evidence gracefully (skipping malformed rows in `FlowSeedReport`), adds unverified drafts (`verified=False`), preserves human-curated metadata, and permanently ratchets `stale=True` on any SHA-256, signature, file, FQCN, module/source-root drift, syntax error, or deletion.
5. **Human Verification & Controlled Rebinding (`verify_flow()`, `rebind_flow()`):** Enforces non-empty human approver IDs via `PolicyEngine.is_valid_human_approver()`, requires explicit confirmation of all 5 contract fields when clearing `stale` or rebinding, preserves old `(verified=True, stale=True)` entries during `rebind_flow()`, checks exact established-event & ordered-subsequence provenance, and writes via `FlowRegistryStore.save()` with optimistic SHA-256 concurrency, `fsync`/`os.replace()`, and `_AuditTransitionGrant` verification.
6. **Tier 1 Compile-Time IR Binding (`IRBuilder.build()`):** Optionally accepts `flow_registry` and `flow_criteria`. After `match_verified_flow()` finds an unambiguous `verified=True, stale=False` match, `_check_flow_binding_relevance()` validates route identity grounding, workflow step/assertion domain consistency, one-to-one actual execution-step input satisfaction, and outcome-aware + clause-scoped negation postcondition support before attaching `IRReusedFlow(binding_mode="compile_time_metadata", executable=False)`.

### Trust and data boundaries

- **Stale snapshot isolation:** Errored files retain `last_parsed_sha != latest_attempted_sha`; both `RepoRetriever` (`include_stale=False`) and `FlowRegistryManager._load_clean_methods()` exclude errored/stale records from reuse and IDF statistics.
- **No inferred contracts:** `seed_from_index()` populates flow evidence solely from extracted signatures/Javadocs without inventing missing preconditions, inputs, postconditions, side effects, or auth states.
- **Human-only approval & provenance:** Automated/LLM/system identities are blocked across `FlowRegistryEntry`, `FlowApprovalAuditEntry`, `verify_flow()`, and `rebind_flow()`. `model_copy(update={"approval_history": ...})` and `with_appended_audit()` reject arbitrary audit fabrication, and `FlowRegistryStore.save()` validates `_AuditTransitionGrant` provenance against on-disk snapshots.
- **Secret isolation in IR binding:** `_check_flow_binding_relevance()` inspects only `VerifiedActionStep.value_ref` identifier tokens and non-secret locator cues—never raw secret values—and rejects unexecuted workflow declarations.

## 4. Slice-by-slice implementation detail

### Slice 1 — incremental `tree-sitter-java` and SQLite FTS5 indexer (`6409f2e`, `b7a208e`)

Implemented across [parser_base.py](../src/indexing/parser_base.py), [java_parser.py](../src/indexing/java_parser.py), [repo_indexer.py](../src/indexing/repo_indexer.py), [repo_retriever.py](../src/indexing/repo_retriever.py), [\_\_init\_\_.py](../src/indexing/__init__.py), and [main.py](../main.py):

- **Dependency pins & AST parser:** Pinned `tree-sitter==0.27.0` and `tree-sitter-java==0.23.5` in [requirements.txt](../requirements.txt). `TreeSitterJavaParser` extracts packages, enclosing/nested FQCNs (`Outer.Inner`), `extends`/`implements`/imports/compositions/calls/navigation relations, Javadoc annotations/tags (`@param`, preconditions/postconditions/side effects/auth/routes), `@FindBy`, grouped `@FindBys` (`group_kind="find_bys"`) and `@FindAll` (`group_kind="find_all"`), `By.*` inside both methods and constructors, constant declarations with name/value strategy inference (`_infer_constant_strategy()`), and parameterized `String.format(...)` locators.
- **SQLite `SCHEMA_VERSION = "3"` & FTS5 storage:** `RepoIndexer` maintains relational tables (`index_meta`, `files`, `classes`, `methods`, `locators`, `constants`, `relations`) alongside `unicode61`-tokenized virtual tables (`methods_fts`, `locators_fts`, `classes_fts`). Every file transaction updates relational and FTS rows together; `build_state = 'in_progress'` detects interrupted indexing (`recovered_from_interrupted_run=True`), and schema/parser mismatches trigger clean rebuilds (`schema_rebuilt=True`).
- **Module/root & physical flow identity:** `derive_module_and_source_root()` distinguishes Maven/Gradle multi-module roots (`src/main/java`, `src/test/java`) from `src/`, flat layouts, and root-level reverse-DNS packages (`com/acme/...`, kept unprefixed `flow_scope=""`). `format_flow_id()` emits deterministic IDs (`<flow_scope>::<fqcn>.<method>(<param_types>)` when scoped, `<fqcn>.<method>(<param_types>)` for primary single-module roots), preventing overload and multi-module collisions without unstable DB IDs.
- **Rename detection & failed-rename safety:** Renames resolve through (0) prior `pending_rename_path`, (1) Git rename diffs (`_git_renames()`), (2) unique SHA-256 matching (reporting duplicate-content ambiguity instead of guessing), and (3) conservative `_detect_unstaged_renames()` using repository IDF calculated strictly over clean files (`parse_status='ok' AND latest_attempted_sha=last_parsed_sha`) and rejecting single generic methods, near-ties (`>= 0.85 * top_score`), or directory-only cues. Failed renames preserve the prior valid snapshot via `_record_failed_rename_atomic()`.
- **Multi-signal retrieval (`RepoRetriever`):** `sanitize_fts5_query()` strips FTS5 operator syntax hazards (`.`, `()`, `-`, `:`, `/`, `@`). `search_methods()` unions wide FTS5 pools (`max(top_k * 25, 250)`) with keyset-paginated (`page_size = 500`) route/page/name candidates and scores 7 signals (route, page/component, class/method name, parameter overlap, BM25, auth/preconditions, minor `call_count` tie-breaker). `_lookup_class_row()` enforces conjunctive `module_root` + `source_root` filtering and returns explicit `ClassResolutionResult(status="ambiguous")` whenever duplicate FQCN or simple-name declarations cannot be uniquely resolved.

### Slice 2 — auto-seeded, human-verified flow registry and IR binding (`1dadbdb`)

Implemented across [flow_registry.py](../src/indexing/flow_registry.py), [flow_registry.json](../config/flow_registry.json), [ir.py](../src/models/ir.py), [ir_builder.py](../src/compiler/ir_builder.py), [\_\_init\_\_.py](../src/indexing/__init__.py), and [main.py](../main.py):

- **Strict Pydantic v2 contracts:** `FlowExtractedEvidence`, `FlowApprovalAuditEntry` (`frozen=True`, human `previous_verified_by` check), `FlowRegistryEntry` (`validate_assignment=True`, strict 64-char lowercase hex `source_sha256`, `rebound_from_flow_id`, immutable tuple `approval_history`), `FlowRegistryDocument` (`unique flow_id` validator), `FlowMatchCriteria`, `FlowMatchResult`, and `IRReusedFlow` (`binding_mode="compile_time_metadata"`, `executable=False`, strict `source_sha256` validator, defaulted `reused_flows=[]` on `TestWorkflowIR`).
- **Atomic persistence & provenance guards:** `FlowRegistryStore.load()` detects malformed JSON and tracks `_loaded_sha256`. `FlowRegistryStore.save()` sorts entries deterministically by `flow_id`, enforces per-path `RLock` + optimistic SHA-256 baseline checking, verifies monotonic/ordered-subsequence retention of existing `approval_history`, validates `_AuditTransitionGrant` + `_validate_appended_audit_provenance()` against on-disk snapshots, writes temp files with `os.fsync()`, and swaps via `os.replace()`. Direct `model_copy(update={"approval_history": ...})` mutations and `with_appended_audit()` calls raise `FlowRegistryError`.
- **Clean seeding, stale ratchet, verification & rebinding:** `FlowRegistryManager.seed_from_index()` ignores errored/stale SQLite files, skips per-row malformed JSON evidence cleanly (recording `skipped_malformed` & `skipped_records` in `FlowSeedReport`), never invents contract fields, preserves verified metadata, and permanently marks drifted/errored/deleted flows `stale=True`. `verify_flow()` requires explicit contract reconfirmation (`_require_explicit_contract()`) before clearing `stale`. `rebind_flow()` preserves the old `(verified=True, stale=True)` entry intact, validates every historical snapshot field (`_historical_snapshot_conflict_field()`), rejects duplicates, out-of-order events, and fabricated `action`/`archived_at` timestamps (`target_audit in established_events` + advancing subsequence cursor), and constructs merged history in authoritative `old_entry.approval_history` order ending with `rebound_from`.
- **Ambiguity-safe matching & `IRBuilder` validation:** `match_verified_flow()` returns `status="no_match" | "matched" | "ambiguous"` (never auto-picking when `len(eligible) > 1`). `IRBuilder.build()` preserves existing `flow_registry=None` behavior while enforcing route grounding, workflow step/assertion domain conflict detection (`_CONFLICTING_DOMAIN_TOKENS`), bipartite one-to-one execution-step input matching (rejecting duplicate `USERNAME` slots inflated by combined step text), and `_postcondition_supported_by_texts()` outcome-aware + clause-scoped negation checks (rejecting `"not sent"`, `"not confirmed"`, `"never submitted"`, `"failed to send"`, `"unable to complete"`, and `"unsuccessfully"` without blocking unrelated negated clauses).
- **CLI integration:** `main.py` adds `--seed-registry` to the `index` subcommand (`_index_repo()`), leaving `run`, `compile`, and `serve` unchanged.

## 5. Repository implementation inventory

### Configuration and CLI

- [config/flow_registry.json](../config/flow_registry.json) *(new, Slice 2 — tracked empty default registry `{ "schema_version": "1", "flows": [] }`)*
- [main.py](../main.py) *(added `index` subcommand in Slice 1 and `--seed-registry` in Slice 2)*
- [requirements.txt](../requirements.txt) *(pinned `tree-sitter==0.27.0` and `tree-sitter-java==0.23.5`)*
- [config/settings.py](../config/settings.py) *(unchanged in 4.0b)*
- [config/locator_rules.json](../config/locator_rules.json) *(unchanged in 4.0b)*

### Source modules

- **Indexing & Registry (new in 4.0b Slices 1–2):**
  - [\_\_init\_\_.py](../src/indexing/__init__.py) *(public exports for Slice 1 & Slice 2)*
  - [parser_base.py](../src/indexing/parser_base.py) *(protocol, parsed dataclasses, `derive_module_and_source_root`, `format_flow_id`)*
  - [java_parser.py](../src/indexing/java_parser.py) *(`TreeSitterJavaParser`: `@FindBy`/`@FindBys`/`@FindAll`, `By.*`, constants, constructors, Javadoc, nested FQCNs)*
  - [repo_indexer.py](../src/indexing/repo_indexer.py) *(`RepoIndexer`, `SCHEMA_VERSION = "3"`, FTS5 tables, atomic transactions, crash recovery, conservative IDF rename detection, cross-file resolution)*
  - [repo_retriever.py](../src/indexing/repo_retriever.py) *(`RepoRetriever`, `sanitize_fts5_query`, keyset pagination, 7-signal reranker, conjunctive `module_root`/`source_root` class resolution)*
  - [flow_registry.py](../src/indexing/flow_registry.py) *(`FlowRegistryStore`, `FlowRegistryManager`, `FlowRegistryEntry`, `FlowApprovalAuditEntry`, `match_verified_flow`, provenance validation)*
- **Models & Compiler (Slice 2 non-breaking integration):**
  - [ir.py](../src/models/ir.py) *(added `IRReusedFlow` and defaulted `TestWorkflowIR.reused_flows`)*
  - [ir_builder.py](../src/compiler/ir_builder.py) *(added optional `flow_registry`/`flow_criteria`, `_check_flow_binding_relevance`, `_postcondition_supported_by_texts`, scoped negation detection)*

### Tests

- [test_repo_indexer.py](../tests/unit/test_repo_indexer.py) *(new, Slice 1 — 22 unit tests)*
- [test_flow_registry.py](../tests/unit/test_flow_registry.py) *(new, Slice 2 — 25 unit tests)*
- [test_compiler_and_validator.py](../tests/unit/test_compiler_and_validator.py) *(23 existing compiler/validator tests verifying zero regression)*

## 6. Dependency and environment record

Added in [requirements.txt](../requirements.txt) for Slice 1 (unchanged in Slice 2):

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
tree-sitter==0.27.0
tree-sitter-java==0.23.5
```

Verified on Python `3.12.5` (`Language(tsjava.language())` and `Parser(JAVA_LANGUAGE)`).

## 7. Verification record

Verification status on branch `feat/v4-0b-java-repo-integration` at `HEAD` `1dadbdb42a9d4d7e28c25e4bd4eb3762fce8ec2d`:

| Command / Check | Result | Scope & Attribution |
|---|---:|---|
| `.venv\Scripts\python.exe -m pytest --collect-only -q` | 305 collected (299 non-integration, 6 deselected) | Directly verified in this inspection session (`22` in `test_repo_indexer.py`, `25` in `test_flow_registry.py`) |
| `.venv\Scripts\python.exe -m pytest -m "not integration" -v` *(local unrestricted)* | 299 passed, 6 deselected | User-reported local Windows verification (unrestricted network/symlink access) |
| `.venv\Scripts\python.exe -m pytest -m "not integration" -v` *(offline sandbox)* | 297 passed, 1 skipped, 1 failed, 6 deselected (`170.73s`) | Directly observed inside offline terminal sandbox: `test_file_endpoint_rejects_symlink_escape` skipped (unprivileged symlink); `test_real_full_workflow_and_standalone_compilation` failed only on `npx` offline `ENOTFOUND registry.npmjs.org`; all 297 other tests (including all 22 `test_repo_indexer.py` + 25 `test_flow_registry.py` + 23 `test_compiler_and_validator.py`) passed |
| `git diff --check` | Passed (`exit 0`) | Clean formatting and whitespace hygiene verified on clean tree |
| `git diff 9242e0f..1dadbdb -- config/settings.py config/locator_rules.json src/models/action_log.py` | Empty diff | Verified protected runtime configuration and `TokenTelemetry` contracts untouched |

## 8. Deviations, limitations, and follow-up

- **No changes to protected models or runtime:** `TokenTelemetry` remains 4 integer fields; `TestWorkflowIR.reused_flows` defaults to `[]`, and `IRBuilder.build()` leaves existing compilation identical when `flow_registry=None`.
- **Layout-inferred module & source roots:** `derive_module_and_source_root()` relies on directory/package structure (`src/main/java`, `src/test/java`, reverse-DNS prefixes) rather than parsing `pom.xml`/`build.gradle`.
- **Deferred Tier 2 runtime Java invocation:** `IRReusedFlow.executable` is locked to `False` in Slice 2; generated Python suites emit metadata traceability without cross-process JVM execution.
- **Application-level audit provenance:** `_AuditTransitionGrant`, `model_copy()`, and `FlowRegistryStore.save()` enforce transition consistency inside the Python API, not OS-level file locking or cryptographic signatures on `config/flow_registry.json`.
- **Rule-based postcondition negation:** Scoped clause/preposition negation covers enumerated completion verbs and negation markers deterministically and fails closed on non-matching phrasing rather than invoking an LLM.

## 9. Team handoff

Recommended review sequence for Milestone 4.0b Slices 1–2:

1. Review AST indexing & retrieval in [parser_base.py](../src/indexing/parser_base.py), [java_parser.py](../src/indexing/java_parser.py), [repo_indexer.py](../src/indexing/repo_indexer.py), and [repo_retriever.py](../src/indexing/repo_retriever.py) alongside [test_repo_indexer.py](../tests/unit/test_repo_indexer.py).
2. Review human verification, drift invalidation, ordered-subsequence rebinding, and `IRBuilder` provenance checks in [flow_registry.py](../src/indexing/flow_registry.py), [ir.py](../src/models/ir.py), and [ir_builder.py](../src/compiler/ir_builder.py) alongside [test_flow_registry.py](../tests/unit/test_flow_registry.py).
3. Proceed next to **Milestone 4.0b — Slice 3** (four-layer evidence-based locator deduplication) followed by **Slice 4** (inspected Java Selenium compiler backend, `.patch` export, and team pilot).
