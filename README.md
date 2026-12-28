# AI Company OS

An AI-assisted multi-agent organization experiment built as a single zero-dependency Python 3 file with SQLite persistence. Designed to explore how multi-agent workflows actually behave and break on an Android tablet inside Termux.

## What It Includes
- **Org Chart & Roles:** Human CEO, AI COO (task planning), Head of HR (dynamic specialist spawning), Workers, QA Auditor, and Chief Learning Officer (retrospectives + SOP distillation).
- **Safety & Governance:** Per-agent and company budget caps, sandboxed `WorkspaceToolbelt` (blocks path traversal), unified file diffs, CEO approval gates, and disk snapshot rollback.
- **Deterministic QA Gate:** Runs real `py_compile` and `pytest` checks before LLM review so syntax errors and failing tests fail fast without wasting tokens.
- **API Resilience:** Built-in `User-Agent` header, automatic `429` rate-limit backoff, and `400` (`response_format` / `tool_use_failed`) retry fallback.

## Quickstart
Offline simulation (no API key needed):

    python3 ai_company_os.py --demo

With an OpenAI-compatible API (e.g. Groq or Ollama):

    export LLM_API_KEY="your_key"
    export LLM_BASE_URL="https://api.groq.com/openai/v1"
    export LLM_MODEL="openai/gpt-oss-20b"
    python3 ai_company_os.py --goal "Build a CLI password generator in Python" --workspace ./my_app --interactive

## Key Lessons From Live Testing
- LLM-only code review passed files with stray header lines (`'''filename`); deterministic `py_compile` + `pytest` checks are essential.
- Without human review, auto-generated SOPs can snowball into bureaucracy loops that block future tasks.
- Models like `openai/gpt-oss-20b` may occasionally hallucinate built-in tools (`repo_browser.print_tree`) unless explicitly constrained.
