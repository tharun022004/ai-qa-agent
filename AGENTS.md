# AI QA Agent — Workspace Rules

## Documentation Map
- **Existing Repo Conventions:** @.github/copilot-instructions.md
- **Completed Gate 1 Baseline (Read-Only Reference):**
  - @docs/ai_qa_agent_tdd.md
  - @docs/implementation_report_phase_1_to_5.md
  Do NOT rebuild, overwrite, or regress Gate 1 features already documented here.
- **Active Target Roadmap (Source of Truth for New Work):**
  - @docs/ai_qa_agent_v4_1_implementation_plan.md
  Ignore any other scratch `.txt` files if present.

## Strict Milestone Gate
- We are currently implementing **Milestone 4.0a ONLY**.
- Do NOT implement any Milestone 4.0b components (Java indexer, `tree-sitter-java`, `config/flow_registry.json`, Java compiler backend, or patcher) until Milestone 4.0a passes its Stage A benchmark gates and explicit user approval is given.
- Work one requested slice at a time. Always present a concise plan and wait for approval before editing files.

## Architecture Invariants
- **Core Engine:** Python (local single-developer FastAPI workbench + Selenium MCP + Jinja2 compiler).
- **LLM Safety Boundary:** The LLM proposes actions only; deterministic Python code authorizes, executes, and verifies them. Never leak raw HTML, CSS, XPaths, or resolved secrets into LLM prompts or logs.
- **Credentials:** Reference secrets strictly via `value_ref` environment variables; keep workbench secrets in-memory only.
- **Snapshots & Shadow DOM:** Default snapshots stay compact (80–100 rows; expand only on retry). Use CSS-only selectors inside Shadow DOM (`getShadowRoot().findElement(By.cssSelector(...))`)—never XPath.
- **Windows Compatibility:** Target Windows 11 local execution (`os.name == "nt"`). Preserve headless CI defaults (`AI_QA_HEADLESS=1`), process-tree cleanup, and headed demo window visibility.

## Mandatory Verification After Every Slice
- Unit tests: `.venv\Scripts\python.exe -m pytest -m "not integration" -v`
- Frontend syntax (if JS changed): `node --check src\web\static\app.js`
- Diff hygiene: `git diff --check`
- Do not modify `config/locator_rules.json`, `config/settings.py`, or existing `src/models/*` contracts in breaking ways without explicit approval.