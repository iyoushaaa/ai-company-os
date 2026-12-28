# AI Company OS

An AI-assisted multi-agent organization experiment built as a single zero-dependency Python 3 file with SQLite persistence. Designed to explore how multi-agent workflows actually behave and break on an Android tablet inside Termux.

## What It Includes
- **Org Chart & Roles:** Human CEO, AI COO (task planning), Head of HR (dynamic specialist spawning), Workers, QA Auditor, and Chief Learning Officer (retrospectives + SOP distillation).
- **Safety & Governance:** Per-agent/company budget caps, sandboxed `WorkspaceToolbelt` (blocks path traversal), unified file diffs, CEO approval gates, and disk snapshot rollback.
- **Deterministic QA Gate:** Runs real `py_compile` and `pytest` checks before LLM review so syntax errors and failing tests fail fast without wasting tokens.
- **API Resilience:** Built-in `User-Agent` header, automatic `429` rate-limit backoff, and `400` (`response_format` / `tool_use_failed`) retry fallback.

## Quickstart
Offline simulation (no API key needed):
```bash
## With an OpenAI-compatible API (e.g. Groq or Ollama):
export LLM_API_KEY="your_key"
export LLM_BASE_URL="[https://api.groq.com/openai/v1](https://api.groq.com/openai/v1)"
export LLM_MODEL="openai/gpt-oss-20b"
python3 ai_company_os.py --goal "Build a CLI password generator in Python" --workspace ./my_app --interactive
Key Lessons From Live Testing
​LLM-only code review passed files with stray header lines ('''filename); deterministic py_compile + pytest checks are essential.
​Without human review, auto-generated SOPs can snowball into bureaucracy loops that block future tasks.
​Models like openai/gpt-oss-20b may occasionally hallucinate built-in tools (repo_browser.print_tree) unless explicitly constrained.
Do this in 3 quick steps and you're completely done:
 * Create the GitHub repo: Open github.com/new, name it ai-company-os, keep it Public, check Add a README file, and tap Create repository.
 * Upload ai_company_os.py: Tap Add file → Upload files, upload Ai Company Os.py from Downloads (nothing else—no company_state.db and no API key), and tap Commit changes.
 * Edit README.md: Tap the pencil icon on README.md and paste this in:
# AI Company OS

An AI-assisted multi-agent organization experiment built as a single zero-dependency Python 3 file with SQLite persistence. Designed to explore how multi-agent workflows actually behave and break on an Android tablet inside Termux.

## What It Includes
- **Org Chart & Roles:** Human CEO, AI COO (task planning), Head of HR (dynamic specialist spawning), Workers, QA Auditor, and Chief Learning Officer (retrospectives + SOP distillation).
- **Safety & Governance:** Per-agent/company budget caps, sandboxed `WorkspaceToolbelt` (blocks path traversal), unified file diffs, CEO approval gates, and disk snapshot rollback.
- **Deterministic QA Gate:** Runs real `py_compile` and `pytest` checks before LLM review so syntax errors and failing tests fail fast without wasting tokens.
- **API Resilience:** Built-in `User-Agent` header, automatic `429` rate-limit backoff, and `400` (`response_format` / `tool_use_failed`) retry fallback.

## Quickstart
Offline simulation (no API key needed):
```bash
python3 ai_company_os.py --demo

With an OpenAI-compatible API (e.g. Groq or Ollama):
export LLM_API_KEY="your_key"
export LLM_BASE_URL="[https://api.groq.com/openai/v1](https://api.groq.com/openai/v1)"
export LLM_MODEL="openai/gpt-oss-20b"
python3 ai_company_os.py --goal "Build a CLI password generator in Python" --workspace ./my_app --interactive

Key Lessons From Live Testing
 * LLM-only code review passed files with stray header lines ('''filename); deterministic py_compile + pytest checks are essential.
 * Without human review, auto-generated SOPs can snowball into bureaucracy loops that block future tasks.
 * Models like openai/gpt-oss-20b may occasionally hallucinate built-in tools (repo_browser.print_tree) unless explicitly constrained.

Then just add this link block to the bottom of the LinkedIn post I wrote for you above and hit **Post**:

```text
Repos:
- AI Company OS: https://github.com/iyoushaaa/ai-company-os
- AI Agent: https://github.com/iyoushaaa/Ai-agent
- Kasheer Times: https://github.com/iyoushaaa/kasheer-times
- Kasheer Times v2: https://github.com/iyoushaaa/kasheer-times-v2

