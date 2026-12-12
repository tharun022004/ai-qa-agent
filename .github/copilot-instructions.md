# Project Rules: Low-Token AI Automation Script Generator (v3.0)

## Architecture & Stack
- Follow `docs/ai_qa_agent_tdd.md` (v3.0) strictly.
- Python 3.11+, Pydantic v2, Selenium 4, official Python `mcp` SDK (`mcp==2.3.0`), pinned `@angiejones/mcp-selenium@0.2.3`, `pytest`, and Jinja2.
- Enforce the **Intelligence vs. Authority** boundary: the LLM only proposes intent/actions; deterministic Python modules validate schemas, enforce security/risk policies, verify outcomes, and authorize workflow completion.

## Non-Negotiable Architecture Invariants
1. **Token Minimization:** Never pass raw HTML (`getPageSource`) or XPath strings to the LLM. Send only stripped `ID|tag|label` rows bound to a `snapshot_id`.
2. **Exact v3.0 LLM Contract:** Use `proposed_status` with enum values `CONTINUE`, `PROPOSE_DONE`, `FAIL`, and `NEED_HUMAN`. Never allow the LLM to set `COMPLETE`.
3. **Completion Authority:** Only the deterministic `CompletionGate` may mark a workflow `COMPLETE`, and only after all required steps and mandatory assertions pass.
4. **Secret & Security Isolation:** Never expose real credentials or `{{password}}` templates to the LLM. Resolve `value_ref` pointers locally from environment variables and redact secrets from logs, exceptions, and screenshots.
5. **Trusted Allowlist:** Load the domain allowlist strictly from trusted application config (`config/`), never from untrusted workflow inputs or webpage text.
6. **Snapshot + Pre-Action Validation:** Reject LLM actions referencing expired `snapshot_id` values. Revalidate locators immediately before every interaction (`count == 1`, visible, enabled, unobstructed, clickable).
7. **Deterministic Risk Policy:** Never trust LLM flags for action idempotency. Classify risk locally (`read_only`, `reversible_ui`, `state_changing`, `destructive`) and block automatic retries on non-idempotent or unknown-outcome actions.
8. **Typed IR Compilation:** Compile `action_log.json` into a validated Pydantic `TestWorkflowIR` first, then render Page Objects (`pages/`, `components/`) and `pytest` files via Jinja2 (0 LLM tokens). Validate generated files with `ast.parse()`, import allowlist checks, and `pytest --collect-only`.

## Implementation Discipline – Mandatory
1. Never invent APIs, MCP tool names, parameters, return formats, or package capabilities. Inspect the installed package, live MCP tool schemas, and official documentation before implementation.
2. Pin dependency versions. Do not use floating `latest` versions for reproducible builds.
3. Implement only the current requested phase. Do not prematurely implement future-phase features.
4. Do not leave placeholder functions, fake implementations, TODO-only modules, or silently mocked production behavior.
5. Keep interfaces and Pydantic contracts consistent across all modules.
6. Use dependency injection so MCP, LLM, and browser operations can be mocked in unit tests.
7. Every module must have corresponding tests covering success, failure, and edge cases.
8. Run the complete existing test suite after every phase. Never weaken assertions just to make tests pass.
9. Never proceed to the next phase while the current phase has failing tests.
10. Never expose real secrets in prompts, logs, screenshots, or generated source code.
11. The domain allowlist must come from trusted application configuration, never from untrusted workflow input.
12. Use the exact v3.0 LLM contract: `proposed_status` with `CONTINUE`, `PROPOSE_DONE`, `FAIL`, and `NEED_HUMAN`.
13. Only the deterministic Completion Gate may authorize workflow completion.
14. Record all architectural deviations and explain why they are necessary before implementing them.
15. At the end of each phase, report files created, tests executed, test results, unresolved issues, and deviations from the TDD.
16. Do not claim production readiness based only on passing mocked unit tests.