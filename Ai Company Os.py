#!/usr/bin/env python3
"""
AI Company OS — Unified Multi-Agent Organization Engine (with Sandboxed File Tools)
===================================================================================
Merges core architectural ideas from:
  - Paperclip: Org chart, budgets, approval gates, disk+state rollback, runtime skill injection
  - OneManCompany: Human CEO + AI COO/HR/QA/Coach, dynamic hiring, 1-on-1 coaching, retrospectives
  - MetaGPT: SOP-driven workflows (Code = SOP(Team))
  - AOrchestra: Dynamic on-demand sub-agent creation ("making employees")
  - ChatDev 2.0: Cyclic review-and-revise repair loops & human-in-the-loop checkpoints
  - CrewAI / Self-Improving Agents: Role-based delegation, persistent memory, and auto-distilled SOPs

New in this version:
  - Sandboxed WorkspaceToolbelt (write_file, read_file, list_files, diff_file) confined strictly
    inside --workspace (prevents path traversal outside the workspace directory).
  - Real disk snapshots & rollback: failed/rejected tasks restore the workspace directory to its
    exact prior state on disk.
  - QA audits actual files written to disk, and CEO approval gates display unified file diffs.

Zero external dependencies (Python 3.10+ stdlib only).
Works out of the box in offline demo mode, or connects to any OpenAI-compatible API
(OpenAI, Ollama, OpenRouter, Groq, etc.) via environment variables:
  LLM_API_KEY   - API key (use "ollama" for local Ollama)
  LLM_BASE_URL  - Base URL (default: https://api.openai.com/v1)
  LLM_MODEL     - Model name (default: gpt-4o-mini)

Usage:
  python3 ai_company_os.py --demo
  python3 ai_company_os.py --goal "Build a CLI note manager" --workspace ./my_project
  python3 ai_company_os.py --goal "Build a CLI note manager" --interactive
  python3 ai_company_os.py --inspect
"""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


# =============================================================================
# 1. DATA MODELS (Org Chart, Tasks, Artifacts, Budgets, Snapshots, SOPs)
# =============================================================================

@dataclass
class AgentProfile:
    agent_id: str
    name: str
    role: str
    department: str
    manager_id: str | None
    skills: list[str]
    system_prompt: str
    can_approve: bool = False
    can_hire: bool = False
    can_write_files: bool = True
    max_budget_usd: float = 5.0
    spent_usd: float = 0.0
    tasks_completed: int = 0
    quality_score: float = 1.0  # Rolling 0.0 - 1.0 score


@dataclass
class Task:
    task_id: str
    title: str
    description: str
    required_skills: list[str]
    acceptance_criteria: list[str]
    dependencies: list[str] = field(default_factory=list)
    assignee_id: str | None = None
    status: str = "PENDING"  # PENDING, IN_PROGRESS, IN_REVIEW, REPAIRING, APPROVED, ROLLED_BACK, FAILED
    output: str = ""
    touched_files: list[str] = field(default_factory=list)
    qa_feedback: list[str] = field(default_factory=list)
    repair_attempts: int = 0
    max_repair_attempts: int = 2
    requires_ceo_approval: bool = False


@dataclass
class CompanySOP:
    sop_id: str
    title: str
    applies_to_skills: list[str]
    rules: list[str]
    source: str  # "founding", "retrospective", "ceo_coaching"
    created_at: float = field(default_factory=time.time)


@dataclass
class StateSnapshot:
    snapshot_id: str
    label: str
    timestamp: float
    artifacts: dict[str, str]
    workspace_files: dict[str, bytes]
    budget_spent: float


# =============================================================================
# 2. SANDBOXED WORKSPACE FILE TOOLBELT (Safe File I/O + Diffs + Snapshots)
# =============================================================================

class WorkspaceSecurityError(Exception):
    pass


class WorkspaceToolbelt:
    """
    Confines all agent file operations strictly inside `workspace_root`.
    Blocks path traversal (../), absolute paths outside root, and oversized writes.
    """

    MAX_FILE_BYTES = 256 * 1024  # 256 KB per file guard

    def __init__(self, workspace_root: str | Path) -> None:
        self.root = Path(workspace_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, rel_path: str) -> Path:
        if not rel_path or rel_path.startswith("/") or rel_path.startswith("\\"):
            raise WorkspaceSecurityError(f"Only relative workspace paths are allowed: {rel_path!r}")
        resolved = (self.root / rel_path).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise WorkspaceSecurityError(f"Path escape blocked: {rel_path!r}") from exc
        return resolved

    def list_files(self) -> list[str]:
        files: list[str] = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file():
                files.append(p.relative_to(self.root).as_posix())
        return files

    def read_file(self, rel_path: str) -> str:
        target = self._safe_path(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found in workspace: {rel_path}")
        return target.read_text(encoding="utf-8")

    def write_file(self, rel_path: str, content: str) -> str:
        encoded = content.encode("utf-8")
        if len(encoded) > self.MAX_FILE_BYTES:
            raise WorkspaceSecurityError(
                f"File {rel_path!r} exceeds max allowed size ({self.MAX_FILE_BYTES} bytes)."
            )
        target = self._safe_path(rel_path)
        old_lines = target.read_text(encoding="utf-8").splitlines(keepends=True) if target.is_file() else []
        new_lines = content.splitlines(keepends=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

        diff = "".join(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
                n=2,
            )
        )
        return diff or f"(created/unchanged {rel_path})"

    def capture_disk_state(self) -> dict[str, bytes]:
        state: dict[str, bytes] = {}
        for rel in self.list_files():
            state[rel] = (self.root / rel).read_bytes()
        return state

    def restore_disk_state(self, state: dict[str, bytes]) -> None:
        # Remove files created after snapshot
        for rel in self.list_files():
            if rel not in state:
                (self.root / rel).unlink(missing_ok=True)
        # Restore snapshot files
        for rel, raw in state.items():
            target = self._safe_path(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)

    def execute_tool_call(self, call: dict[str, Any]) -> tuple[str, str | None]:
        """Executes a single structured tool call. Returns (result_text, touched_rel_path)."""
        tool = call.get("tool", "")
        if tool == "write_file":
            path = str(call.get("path", ""))
            content = str(call.get("content", ""))
            diff = self.write_file(path, content)
            return f"Wrote {path} ({len(content)} chars).\n{diff}", path
        if tool == "read_file":
            path = str(call.get("path", ""))
            return self.read_file(path), None
        if tool == "list_files":
            return json.dumps(self.list_files()), None
        raise ValueError(f"Unsupported file tool: {tool!r}")


# =============================================================================
# 3. PERSISTENT COMPANY MEMORY & LEDGER (SQLite)
# =============================================================================

class CompanyDatabase:
    """Stores org chart, memories, SOPs, run history, and cost ledger."""

    def __init__(self, db_path: str = "company_state.db") -> None:
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS agents (
                agent_id TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL,
                lesson TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sops (
                sop_id TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL,
                action TEXT NOT NULL,
                tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_history (
                run_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            """
        )
        self.conn.commit()

    def save_agent(self, agent: AgentProfile) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO agents (agent_id, data) VALUES (?, ?)",
            (agent.agent_id, json.dumps(asdict(agent))),
        )
        self.conn.commit()

    def load_agents(self) -> dict[str, AgentProfile]:
        rows = self.conn.execute("SELECT data FROM agents").fetchall()
        return {
            (d := json.loads(r["data"]))["agent_id"]: AgentProfile(**d)
            for r in rows
        }

    def add_memory(self, agent_id: str, lesson: str, source: str) -> None:
        self.conn.execute(
            "INSERT INTO agent_memory (agent_id, lesson, source, created_at) VALUES (?, ?, ?, ?)",
            (agent_id, lesson, source, time.time()),
        )
        self.conn.commit()

    def get_memories(self, agent_id: str, limit: int = 8) -> list[str]:
        rows = self.conn.execute(
            "SELECT lesson FROM agent_memory WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        return [r["lesson"] for r in rows]

    def save_sop(self, sop: CompanySOP) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO sops (sop_id, data) VALUES (?, ?)",
            (sop.sop_id, json.dumps(asdict(sop))),
        )
        self.conn.commit()

    def load_sops(self) -> list[CompanySOP]:
        rows = self.conn.execute("SELECT data FROM sops").fetchall()
        return [CompanySOP(**json.loads(r["data"])) for r in rows]

    def record_cost(self, agent_id: str, action: str, tokens: int, cost_usd: float) -> None:
        self.conn.execute(
            "INSERT INTO ledger (agent_id, action, tokens, cost_usd, created_at) VALUES (?, ?, ?, ?, ?)",
            (agent_id, action, tokens, cost_usd, time.time()),
        )
        self.conn.commit()

    def total_spent(self) -> float:
        row = self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM ledger").fetchone()
        return float(row["total"])

    def save_run(self, run_id: str, goal: str, status: str, summary: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO run_history (run_id, goal, status, summary, created_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, goal, status, summary, time.time()),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


# =============================================================================
# 4. LLM BACKENDS (Real OpenAI-Compatible API + Offline Simulator)
# =============================================================================

@dataclass
class LLMResponse:
    content: str
    tokens_used: int
    cost_usd: float


class BaseLLM:
    def complete(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> LLMResponse:
        raise NotImplementedError


class OpenAICompatibleLLM(BaseLLM):
    """Works with OpenAI, Ollama, Groq, OpenRouter, or any /v1/chat/completions server."""

    def __init__(self, api_key: str, base_url: str, model: str, cost_per_1k_tokens: float = 0.002) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.cost_per_1k_tokens = cost_per_1k_tokens

    def complete(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> LLMResponse:
        url = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.3,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM API request failed ({url}): {exc}") from exc

        content = data["choices"][0]["message"]["content"]
        tokens = int(data.get("usage", {}).get("total_tokens", len(content) // 4))
        cost = round((tokens / 1000.0) * self.cost_per_1k_tokens, 6)
        return LLMResponse(content=content, tokens_used=tokens, cost_usd=cost)


class MockCompanyLLM(BaseLLM):
    """
    Offline simulator that emits real file tool calls (write_file) so you can watch
    agents create real files on disk, fail QA on missing input validation, repair the
    actual Python file, pass QA, and distill a new SOP for future runs.
    """

    def __init__(self) -> None:
        self._attempt_counts: dict[str, int] = {}

    def complete(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> LLMResponse:
        sp = system_prompt.lower()
        up = user_prompt.lower()

        # 1. COO Task Decomposition
        if "chief operating officer" in sp and "decompose" in up:
            plan = {
                "tasks": [
                    {
                        "title": "Product Spec & Architecture",
                        "description": "Write docs/spec.md defining user stories, CLI interface, and storage format.",
                        "required_skills": ["product_strategy", "system_architecture"],
                        "acceptance_criteria": [
                            "Creates docs/spec.md",
                            "Defines clear CLI commands and data model",
                        ],
                        "dependencies": [],
                        "requires_ceo_approval": True,
                    },
                    {
                        "title": "Core Implementation",
                        "description": "Implement src/app.py with input validation and structured error handling.",
                        "required_skills": ["python_engineering", "security_hardening"],
                        "acceptance_criteria": [
                            "Creates src/app.py",
                            "Includes validate_input() security check",
                            "Includes structured try/except error handling",
                        ],
                        "dependencies": ["Product Spec & Architecture"],
                        "requires_ceo_approval": False,
                    },
                    {
                        "title": "Launch Documentation & Rollout Plan",
                        "description": "Write README.md with quickstart instructions and rollback steps.",
                        "required_skills": ["technical_writing"],
                        "acceptance_criteria": [
                            "Creates README.md",
                            "Includes quickstart and rollback checklist",
                        ],
                        "dependencies": ["Core Implementation"],
                        "requires_ceo_approval": True,
                    },
                ]
            }
            return LLMResponse(json.dumps(plan), tokens_used=420, cost_usd=0.00084)

        # 2. HR Dynamic Employee Creation ("Making Employees")
        if "head of hr" in sp and "design a new specialist" in up:
            skill = "security_hardening" if "security_hardening" in up else "technical_writing"
            if skill == "security_hardening":
                hire = {
                    "name": "Nadia (AppSec Engineer)",
                    "role": "Application Security Engineer",
                    "department": "Engineering",
                    "skills": ["python_engineering", "security_hardening", "threat_modeling"],
                    "system_prompt": (
                        "You are Nadia, an Application Security Engineer. You write defensive, "
                        "input-validated Python code directly to workspace files using write_file."
                    ),
                }
            else:
                hire = {
                    "name": "Tariq (Tech Writer)",
                    "role": "Technical Writer",
                    "department": "Product",
                    "skills": ["technical_writing", "documentation", "release_management"],
                    "system_prompt": (
                        "You are Tariq, a Technical Writer. You write crisp READMEs and rollback "
                        "runbooks directly to workspace files using write_file."
                    ),
                }
            return LLMResponse(json.dumps(hire), tokens_used=280, cost_usd=0.00056)

        # 3. QA Auditor (Inspects actual workspace file contents passed in prompt!)
        if "qa & reliability auditor" in sp:
            files_section = up.split("workspace files touched:", 1)[-1]
            if "core implementation" in up and "def validate_input" not in files_section:
                verdict = {
                    "passed": False,
                    "score": 0.50,
                    "defects": [
                        "src/app.py is missing validate_input() for untrusted user input.",
                        "src/app.py lacks structured error handling around storage operations.",
                    ],
                    "repair_instructions": (
                        "Rewrite src/app.py to add def validate_input(text: str) and wrap "
                        "file operations in explicit error handling."
                    ),
                }
            else:
                verdict = {
                    "passed": True,
                    "score": 0.96,
                    "defects": [],
                    "repair_instructions": "",
                }
            return LLMResponse(json.dumps(verdict), tokens_used=260, cost_usd=0.00052)

        # 4. Coach / Trainer (Retrospective -> Agent Memory + New Company SOP)
        if "chief learning officer" in sp:
            coaching = {
                "agent_lessons": [
                    {
                        "role_hint": "Security",
                        "lesson": "Always include def validate_input() and structured error handling in src/app.py on the first draft.",
                    }
                ],
                "new_sop": {
                    "title": "Mandatory Security & Error-Handling Pre-Flight",
                    "applies_to_skills": ["python_engineering", "security_hardening"],
                    "rules": [
                        "Every Python module must define validate_input() for external arguments.",
                        "Wrap all I/O calls in explicit try/except error boundaries.",
                    ],
                },
            }
            return LLMResponse(json.dumps(coaching), tokens_used=310, cost_usd=0.00062)

        # 5. Worker Execution (Emits structured JSON with real write_file tool calls!)
        key = "impl" if up.startswith("task: core implementation") else ("spec" if up.startswith("task: product spec") else "docs")
        self._attempt_counts[key] = self._attempt_counts.get(key, 0) + 1
        attempt = self._attempt_counts[key]

        if key == "spec":
            payload = {
                "summary": "Authored docs/spec.md with CLI contract and storage schema.",
                "tool_calls": [
                    {
                        "tool": "write_file",
                        "path": "docs/spec.md",
                        "content": (
                            "# Product Specification\n\n"
                            "## CLI Commands\n"
                            "- `add <note>`: Validate and append a timestamped note.\n"
                            "- `list`: Display saved notes.\n\n"
                            "## Storage\n"
                            "- Local JSON file `notes.json` inside the working directory.\n"
                        ),
                    }
                ],
            }
        elif key == "impl":
            if attempt == 1 and "mandatory security & error-handling pre-flight" not in up:
                # Initial draft intentionally omits validate_input() -> triggers QA repair!
                code = (
                    '"""Simple CLI Note App (v1 draft)."""\n'
                    "import json\n"
                    "from pathlib import Path\n\n"
                    "DB = Path('notes.json')\n\n"
                    "def add_note(text: str) -> None:\n"
                    "    notes = json.loads(DB.read_text()) if DB.exists() else []\n"
                    "    notes.append(text)\n"
                    "    DB.write_text(json.dumps(notes, indent=2))\n"
                )
                payload = {
                    "summary": "Created initial src/app.py implementation.",
                    "tool_calls": [{"tool": "write_file", "path": "src/app.py", "content": code}],
                }
            else:
                code = (
                    '"""Hardened CLI Note App (v2)."""\n'
                    "import json\n"
                    "from pathlib import Path\n\n"
                    "DB = Path('notes.json')\n"
                    "MAX_LEN = 500\n\n"
                    "def validate_input(text: str) -> str:\n"
                    "    cleaned = text.strip()\n"
                    "    if not cleaned or len(cleaned) > MAX_LEN:\n"
                    "        raise ValueError(f'Note must be 1..{MAX_LEN} characters.')\n"
                    "    return cleaned\n\n"
                    "def add_note(text: str) -> None:\n"
                    "    safe_text = validate_input(text)\n"
                    "    try:\n"
                    "        notes = json.loads(DB.read_text(encoding='utf-8')) if DB.exists() else []\n"
                    "        notes.append(safe_text)\n"
                    "        DB.write_text(json.dumps(notes, indent=2), encoding='utf-8')\n"
                    "    except (OSError, json.JSONDecodeError) as exc:\n"
                    "        raise RuntimeError(f'Failed to persist note: {exc}') from exc\n"
                )
                payload = {
                    "summary": "Hardened src/app.py with validate_input() and structured error handling.",
                    "tool_calls": [{"tool": "write_file", "path": "src/app.py", "content": code}],
                }
        else:
            payload = {
                "summary": "Created README.md with quickstart and rollback instructions.",
                "tool_calls": [
                    {
                        "tool": "write_file",
                        "path": "README.md",
                        "content": (
                            "# CLI Note App\n\n"
                            "## Quickstart\n"
                            "Run `python3 src/app.py` to manage validated local notes.\n\n"
                            "## Rollback Checklist\n"
                            "1. Stop active runs.\n"
                            "2. Restore last verified workspace snapshot.\n"
                            "3. Re-run QA verification.\n"
                        ),
                    }
                ],
            }
        return LLMResponse(json.dumps(payload), tokens_used=380, cost_usd=0.00076)


# =============================================================================
# 5. GOVERNANCE & SAFETY LAYER (Budgets, Approval Gates, Disk+State Rollback)
# =============================================================================

class BudgetExceededError(Exception):
    pass


class GovernanceController:
    """Enforces budget caps, approval gates, and versioned disk + state snapshots."""

    def __init__(
        self,
        db: CompanyDatabase,
        tools: WorkspaceToolbelt,
        company_budget_usd: float = 2.0,
        interactive_approvals: bool = False,
    ) -> None:
        self.db = db
        self.tools = tools
        self.company_budget_usd = company_budget_usd
        self.interactive_approvals = interactive_approvals
        self.snapshots: list[StateSnapshot] = []
        self.artifacts: dict[str, str] = {}

    def check_and_charge(self, agent: AgentProfile, action: str, resp: LLMResponse) -> None:
        projected_company = self.db.total_spent() + resp.cost_usd
        projected_agent = agent.spent_usd + resp.cost_usd
        if projected_company > self.company_budget_usd:
            raise BudgetExceededError(
                f"Company budget cap (${self.company_budget_usd:.4f}) exceeded "
                f"(projected: ${projected_company:.4f})."
            )
        if projected_agent > agent.max_budget_usd:
            raise BudgetExceededError(
                f"Agent {agent.name} budget cap (${agent.max_budget_usd:.4f}) exceeded."
            )
        agent.spent_usd = round(projected_agent, 6)
        self.db.record_cost(agent.agent_id, action, resp.tokens_used, resp.cost_usd)
        self.db.save_agent(agent)

    def take_snapshot(self, label: str) -> StateSnapshot:
        snap = StateSnapshot(
            snapshot_id=f"snap_{uuid.uuid4().hex[:8]}",
            label=label,
            timestamp=time.time(),
            artifacts=copy.deepcopy(self.artifacts),
            workspace_files=self.tools.capture_disk_state(),
            budget_spent=self.db.total_spent(),
        )
        self.snapshots.append(snap)
        return snap

    def rollback_to_last_snapshot(self) -> StateSnapshot | None:
        if not self.snapshots:
            return None
        last = self.snapshots[-1]
        self.artifacts = copy.deepcopy(last.artifacts)
        self.tools.restore_disk_state(last.workspace_files)
        return last

    def request_ceo_approval(self, title: str, preview: str) -> tuple[bool, str]:
        """Human-in-the-loop gate showing summary and file diffs."""
        if not self.interactive_approvals:
            return True, "Auto-approved (demo mode)"
        print("\n" + "=" * 60)
        print(f"[CEO APPROVAL GATE] {title}")
        print("-" * 60)
        print(preview[:1200])
        print("-" * 60)
        choice = input("Approve? [y]es / [n]o (rollback) / [c]oach & revise: ").strip().lower()
        if choice.startswith("y"):
            return True, "Approved by CEO"
        if choice.startswith("c"):
            note = input("Enter 1-on-1 coaching feedback: ").strip()
            return False, note or "Needs revision per CEO"
        return False, "Rejected by CEO"


# =============================================================================
# 6. THE AI COMPANY OS (Orchestrator + HR + Workers + File Tools + QA + Coach)
# =============================================================================

class AICompanyOS:
    """
    Full company lifecycle with real sandboxed file execution:
      1. CEO sets Goal, Budget & Workspace directory
      2. COO decomposes Goal into a Task DAG using Company SOPs
      3. HR checks skills & dynamically spawns missing specialist employees
      4. Workers execute tasks and write real files inside the sandboxed workspace
      5. QA audits actual disk files -> triggers Repair Loops -> Disk Rollback if unrecoverable
      6. CEO approves gated deliverables (with unified diffs)
      7. Coach runs Retrospective -> updates Agent Memories & distills new SOPs
    """

    def __init__(
        self,
        llm: BaseLLM,
        workspace_dir: str | Path = "./company_workspace",
        db_path: str = "company_state.db",
        budget_usd: float = 2.0,
        interactive: bool = False,
        logger: Callable[[str], None] = print,
    ) -> None:
        self.llm = llm
        self.db = CompanyDatabase(db_path)
        self.tools = WorkspaceToolbelt(workspace_dir)
        self.gov = GovernanceController(
            self.db,
            self.tools,
            company_budget_usd=budget_usd,
            interactive_approvals=interactive,
        )
        self.log = logger
        self.agents: dict[str, AgentProfile] = self.db.load_agents()
        self.sops: list[CompanySOP] = self.db.load_sops()
        self._bootstrap_founding_team()

    def _bootstrap_founding_team(self) -> None:
        if self.agents:
            return

        founding = [
            AgentProfile(
                agent_id="ceo_human",
                name="You (CEO)",
                role="Chief Executive Officer",
                department="Executive",
                manager_id=None,
                skills=["vision", "governance", "final_approval"],
                system_prompt="Human CEO and final decision authority.",
                can_approve=True,
                can_hire=True,
                can_write_files=True,
                max_budget_usd=100.0,
            ),
            AgentProfile(
                agent_id="coo_01",
                name="Atlas (COO)",
                role="Chief Operating Officer",
                department="Management",
                manager_id="ceo_human",
                skills=["planning", "task_decomposition", "delegation", "operations"],
                system_prompt=(
                    "You are Atlas, the Chief Operating Officer. You decompose high-level goals "
                    "into structured, dependency-ordered tasks with clear skills and acceptance criteria."
                ),
                can_approve=True,
                can_write_files=False,
                max_budget_usd=2.0,
            ),
            AgentProfile(
                agent_id="hr_01",
                name="Maya (Head of HR)",
                role="Head of HR & Talent",
                department="People",
                manager_id="ceo_human",
                skills=["recruiting", "agent_design", "org_design"],
                system_prompt=(
                    "You are Maya, Head of HR. When a task requires skills not present in the org, "
                    "you design a new specialist AI employee with focused skills and a sharp system prompt."
                ),
                can_hire=True,
                can_write_files=False,
                max_budget_usd=1.0,
            ),
            AgentProfile(
                agent_id="qa_01",
                name="Vera (QA Auditor)",
                role="QA & Reliability Auditor",
                department="Quality",
                manager_id="coo_01",
                skills=["qa_review", "debugging", "verification", "rollback_triage"],
                system_prompt=(
                    "You are Vera, the QA & Reliability Auditor. You inspect actual files written to "
                    "the workspace against acceptance criteria and give concrete repair instructions."
                ),
                can_write_files=False,
                max_budget_usd=1.5,
            ),
            AgentProfile(
                agent_id="coach_01",
                name="Soren (Chief Learning Officer)",
                role="Chief Learning Officer",
                department="Learning",
                manager_id="ceo_human",
                skills=["coaching", "retrospectives", "sop_distillation"],
                system_prompt=(
                    "You are Soren, the Chief Learning Officer. After projects, you analyze defects "
                    "and successes to coach employees (updating their memory) and distill new Company SOPs."
                ),
                can_write_files=False,
                max_budget_usd=1.0,
            ),
            AgentProfile(
                agent_id="pm_01",
                name="Elena (Product Architect)",
                role="Product Manager & Architect",
                department="Product",
                manager_id="coo_01",
                skills=["product_strategy", "system_architecture", "requirements"],
                system_prompt=(
                    "You are Elena, a Product Manager & Systems Architect. You write crisp specifications "
                    "and module contracts directly into workspace files using write_file."
                ),
                can_write_files=True,
                max_budget_usd=1.5,
            ),
        ]
        for ag in founding:
            self.agents[ag.agent_id] = ag
            self.db.save_agent(ag)

        founding_sop = CompanySOP(
            sop_id="sop_founding_01",
            title="Core Delivery Standard",
            applies_to_skills=["product_strategy", "system_architecture", "python_engineering", "technical_writing"],
            rules=[
                "Write real deliverables to workspace files using write_file tool calls.",
                "Every deliverable must directly satisfy all listed acceptance criteria.",
            ],
            source="founding",
        )
        self.sops.append(founding_sop)
        self.db.save_sop(founding_sop)

    def _build_runtime_context(self, agent: AgentProfile, task: Task) -> str:
        relevant_sops = [
            sop
            for sop in self.sops
            if not sop.applies_to_skills
            or any(s in sop.applies_to_skills for s in task.required_skills)
        ]
        memories = self.db.get_memories(agent.agent_id)
        existing_files = self.tools.list_files()

        parts: list[str] = [f"CURRENT WORKSPACE FILES: {existing_files}"]
        if relevant_sops:
            sop_lines = [f"- [{sop.title}]: {'; '.join(sop.rules)}" for sop in relevant_sops]
            parts.append("COMPANY SOPs (MANDATORY):\n" + "\n".join(sop_lines))
        if memories:
            parts.append("PERSONAL COACHING MEMORY:\n" + "\n".join(f"- {m}" for m in memories))
        return "\n\n".join(parts)

    def plan_goal(self, goal: str) -> list[Task]:
        coo = self.agents["coo_01"]
        self.log(f"\n[COO: {coo.name}] Decomposing goal into executable task graph...")
        prompt = (
            f"Decompose this company goal into 2-4 concrete tasks in JSON format:\n"
            f"GOAL: {goal}\n\n"
            f"Return JSON: {{\"tasks\": [{{\"title\": str, \"description\": str, "
            f"\"required_skills\": [str], \"acceptance_criteria\": [str], "
            f"\"dependencies\": [str], \"requires_ceo_approval\": bool}}]}}"
        )
        resp = self.llm.complete(coo.system_prompt, prompt, json_mode=True)
        self.gov.check_and_charge(coo, "plan_goal", resp)
        data = json.loads(resp.content)

        tasks: list[Task] = []
        for idx, item in enumerate(data.get("tasks", []), start=1):
            tasks.append(
                Task(
                    task_id=f"T{idx}",
                    title=item["title"],
                    description=item["description"],
                    required_skills=item.get("required_skills", []),
                    acceptance_criteria=item.get("acceptance_criteria", []),
                    dependencies=item.get("dependencies", []),
                    requires_ceo_approval=bool(item.get("requires_ceo_approval", False)),
                )
            )
        for t in tasks:
            self.log(f"  - {t.task_id}: {t.title} | skills={t.required_skills} | gate={t.requires_ceo_approval}")
        return tasks

    def assign_or_hire(self, task: Task) -> AgentProfile:
        workers = [
            ag for ag in self.agents.values()
            if ag.agent_id not in {"ceo_human", "coo_01", "hr_01", "qa_01", "coach_01"}
        ]
        best_agent: AgentProfile | None = None
        best_overlap = 0
        for ag in workers:
            overlap = len(set(ag.skills) & set(task.required_skills))
            if overlap > best_overlap:
                best_overlap = overlap
                best_agent = ag

        if best_agent and best_overlap == len(task.required_skills):
            task.assignee_id = best_agent.agent_id
            self.log(f"[HR] Matched existing employee {best_agent.name} -> {task.task_id}")
            return best_agent

        hr = self.agents["hr_01"]
        missing = sorted(set(task.required_skills) - (set(best_agent.skills) if best_agent else set()))
        self.log(f"[HR: {hr.name}] Skill gap detected {missing} for {task.task_id}. Spawning new specialist...")

        prompt = (
            f"Design a new specialist AI employee in JSON for task '{task.title}'.\n"
            f"Required skills: {task.required_skills}\n"
            f"Missing skills: {missing}\n"
            f"Return JSON: {{\"name\": str, \"role\": str, \"department\": str, "
            f"\"skills\": [str], \"system_prompt\": str}}"
        )
        resp = self.llm.complete(hr.system_prompt, prompt, json_mode=True)
        self.gov.check_and_charge(hr, "hire_employee", resp)
        spec = json.loads(resp.content)

        new_id = f"emp_{uuid.uuid4().hex[:6]}"
        new_agent = AgentProfile(
            agent_id=new_id,
            name=spec["name"],
            role=spec["role"],
            department=spec.get("department", "Operations"),
            manager_id="coo_01",
            skills=list(set(spec.get("skills", []) + task.required_skills)),
            system_prompt=spec["system_prompt"],
            can_write_files=True,
            max_budget_usd=1.5,
        )
        self.agents[new_id] = new_agent
        self.db.save_agent(new_agent)
        task.assignee_id = new_id
        self.log(f"  + HIRED: {new_agent.name} ({new_agent.role}) | skills={new_agent.skills}")
        return new_agent

    def execute_and_verify_task(self, task: Task, worker: AgentProfile, prior_outputs: dict[str, str]) -> bool:
        qa = self.agents["qa_01"]
        snap = self.gov.take_snapshot(f"before_{task.task_id}")
        self.log(f"\n[EXECUTION] {worker.name} starting {task.task_id}: {task.title} (snapshot={snap.snapshot_id})")

        runtime_ctx = self._build_runtime_context(worker, task)
        dep_context = "\n\n".join(
            f"### Upstream Artifact ({dep}):\n{prior_outputs[dep]}"
            for dep in task.dependencies
            if dep in prior_outputs
        )

        while task.repair_attempts <= task.max_repair_attempts:
            task.status = "IN_PROGRESS" if task.repair_attempts == 0 else "REPAIRING"
            feedback_block = (
                "\n\nPREVIOUS QA / CEO FEEDBACK TO FIX:\n" + "\n".join(f"- {fb}" for fb in task.qa_feedback)
                if task.qa_feedback
                else ""
            )
            worker_prompt = (
                f"Task: {task.title}\n"
                f"Description: {task.description}\n"
                f"Acceptance Criteria:\n" + "\n".join(f"- {c}" for c in task.acceptance_criteria)
                + f"\n\n{runtime_ctx}"
                + (f"\n\n{dep_context}" if dep_context else "")
                + feedback_block
                + "\n\nReturn JSON with your summary and sandboxed file tool_calls:\n"
                + "{\"summary\": str, \"tool_calls\": [{\"tool\": \"write_file\", \"path\": str, \"content\": str}]}"
            )
            w_resp = self.llm.complete(worker.system_prompt, worker_prompt, json_mode=True)
            self.gov.check_and_charge(worker, f"execute_{task.task_id}", w_resp)

            # Parse worker JSON & execute sandboxed file tool calls
            try:
                parsed = json.loads(w_resp.content)
            except json.JSONDecodeError:
                parsed = {"summary": w_resp.content, "tool_calls": []}

            summary = str(parsed.get("summary", ""))
            tool_calls = parsed.get("tool_calls", [])
            diffs: list[str] = []
            touched: list[str] = []

            for call in tool_calls:
                if call.get("tool") == "write_file" and not worker.can_write_files:
                    raise PermissionError(f"{worker.name} does not have file-write permission.")
                result_text, touched_path = self.tools.execute_tool_call(call)
                if touched_path:
                    touched.append(touched_path)
                    diffs.append(result_text)
                    self.log(f"  [FILE TOOL] {worker.name} wrote -> {touched_path}")

            task.output = summary
            task.touched_files = sorted(set(task.touched_files + touched))

            # Build real disk-file audit payload for QA
            file_contents_block = "\n\n".join(
                f"--- FILE: {rel} ---\n{self.tools.read_file(rel)}"
                for rel in task.touched_files
                if (self.tools.root / rel).is_file()
            )

            # QA Oversight Audit (reads actual files from workspace!)
            task.status = "IN_REVIEW"
            qa_prompt = (
                f"Audit this deliverable for task '{task.title}'.\n"
                f"Acceptance Criteria: {task.acceptance_criteria}\n"
                f"Worker Summary: {summary}\n\n"
                f"WORKSPACE FILES TOUCHED:\n{file_contents_block or '(no files written)'}\n\n"
                f"Return JSON: {{\"passed\": bool, \"score\": float, "
                f"\"defects\": [str], \"repair_instructions\": str}}"
            )
            qa_resp = self.llm.complete(qa.system_prompt, qa_prompt, json_mode=True)
            self.gov.check_and_charge(qa, f"qa_{task.task_id}", qa_resp)
            verdict = json.loads(qa_resp.content)

            if verdict.get("passed"):
                score = float(verdict.get("score", 0.9))
                self.log(f"  [QA: {qa.name}] PASSED (score={score:.2f}) | files={task.touched_files}")

                # CEO Approval Gate (shows summary + real file diffs)
                if task.requires_ceo_approval:
                    preview = f"Summary: {summary}\n\n" + "\n".join(diffs)
                    approved, note = self.gov.request_ceo_approval(task.title, preview)
                    if not approved:
                        self.log(f"  [CEO GATE] Returned for revision: {note}")
                        task.qa_feedback.append(f"CEO feedback: {note}")
                        task.repair_attempts += 1
                        continue
                    self.log(f"  [CEO GATE] {note}")

                self.gov.artifacts[task.title] = f"{summary} (files: {task.touched_files})"
                worker.tasks_completed += 1
                worker.quality_score = round((worker.quality_score + score) / 2.0, 2)
                self.db.save_agent(worker)
                task.status = "APPROVED"
                return True

            # QA Failed -> Trigger Repair Loop
            defects = verdict.get("defects", ["Did not meet acceptance criteria"])
            repair_note = verdict.get("repair_instructions", "Fix all listed defects.")
            self.log(f"  [QA: {qa.name}] FAILED -> Defects: {defects}")
            self.log(f"  [REPAIR LOOP] Sending back to {worker.name} (attempt {task.repair_attempts + 1}/{task.max_repair_attempts})")
            task.qa_feedback.extend(defects)
            task.qa_feedback.append(f"Repair instructions: {repair_note}")
            task.repair_attempts += 1

        # Exceeded repair limit -> Rollback BOTH state AND disk files!
        restored = self.gov.rollback_to_last_snapshot()
        task.status = "ROLLED_BACK"
        self.log(
            f"  [DISK ROLLBACK] {task.task_id} failed after {task.max_repair_attempts} repairs. "
            f"Restored workspace & state snapshot: {restored.snapshot_id if restored else 'none'}"
        )
        return False

    def run_retrospective(self, goal: str, tasks: list[Task]) -> None:
        coach = self.agents["coach_01"]
        defects_log = [
            {"task": t.title, "assignee": self.agents[t.assignee_id].name, "feedback": t.qa_feedback}
            for t in tasks
            if t.qa_feedback and t.assignee_id
        ]
        if not defects_log:
            self.log(f"\n[COACH: {coach.name}] Clean run with zero defects. No new SOP needed.")
            return

        self.log(f"\n[COACH: {coach.name}] Running post-project retrospective & distilling learnings...")
        prompt = (
            f"Goal: {goal}\n"
            f"QA Defect History: {json.dumps(defects_log)}\n\n"
            f"Generate coaching lessons and a reusable Company SOP in JSON:\n"
            f"{{\"agent_lessons\": [{{\"role_hint\": str, \"lesson\": str}}], "
            f"\"new_sop\": {{\"title\": str, \"applies_to_skills\": [str], \"rules\": [str]}}}}"
        )
        resp = self.llm.complete(coach.system_prompt, prompt, json_mode=True)
        self.gov.check_and_charge(coach, "retrospective", resp)
        result = json.loads(resp.content)

        for item in result.get("agent_lessons", []):
            hint = item.get("role_hint", "").lower()
            lesson = item.get("lesson", "")
            for ag in self.agents.values():
                if hint and (hint in ag.role.lower() or hint in ag.name.lower()):
                    self.db.add_memory(ag.agent_id, lesson, source="retrospective")
                    self.log(f"  + COACHED {ag.name}: \"{lesson}\"")

        sop_data = result.get("new_sop")
        if sop_data and sop_data.get("title"):
            new_sop = CompanySOP(
                sop_id=f"sop_{uuid.uuid4().hex[:6]}",
                title=sop_data["title"],
                applies_to_skills=sop_data.get("applies_to_skills", []),
                rules=sop_data.get("rules", []),
                source="retrospective",
            )
            self.sops.append(new_sop)
            self.db.save_sop(new_sop)
            self.log(f"  + NEW COMPANY SOP DISTILLED: [{new_sop.title}] -> {new_sop.rules}")

    def run_goal(self, goal: str) -> dict[str, Any]:
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        self.log("=" * 72)
        self.log(f"AI COMPANY OS | Run {run_id} | Budget Cap: ${self.gov.company_budget_usd:.2f}")
        self.log(f"WORKSPACE: {self.tools.root}")
        self.log(f"CEO GOAL:  {goal}")
        self.log("=" * 72)

        tasks = self.plan_goal(goal)
        completed_outputs: dict[str, str] = {}
        all_ok = True

        remaining = list(tasks)
        while remaining:
            progressed = False
            for task in list(remaining):
                if all(dep in completed_outputs for dep in task.dependencies):
                    worker = self.assign_or_hire(task)
                    ok = self.execute_and_verify_task(task, worker, completed_outputs)
                    if ok:
                        completed_outputs[task.title] = f"{task.output} (files: {task.touched_files})"
                    else:
                        all_ok = False
                    remaining.remove(task)
                    progressed = True
            if not progressed:
                self.log("[COO] Dependency cycle or blocked upstream task detected. Halting remaining tasks.")
                all_ok = False
                break

        self.run_retrospective(goal, tasks)

        status = "COMPLETED" if all_ok else "PARTIAL_OR_ROLLED_BACK"
        total_cost = self.db.total_spent()
        files_on_disk = self.tools.list_files()
        summary = f"{len(completed_outputs)}/{len(tasks)} tasks approved | Files: {files_on_disk} | Cost: ${total_cost:.5f}"
        self.db.save_run(run_id, goal, status, summary)

        self.log("\n" + "=" * 72)
        self.log(f"RUN {status} | {summary}")
        self.log("=" * 72)
        return {
            "run_id": run_id,
            "status": status,
            "total_cost_usd": total_cost,
            "workspace_files": files_on_disk,
            "org_size": len(self.agents),
            "sop_count": len(self.sops),
        }

    def print_company_status(self) -> None:
        print("\n--- ORG CHART ---")
        for ag in self.agents.values():
            mgr = self.agents[ag.manager_id].name if ag.manager_id in self.agents else "Board"
            print(
                f"  [{ag.department}] {ag.name} ({ag.role}) | Reports to: {mgr} | "
                f"WriteFiles: {ag.can_write_files} | Quality: {ag.quality_score:.2f} | Spent: ${ag.spent_usd:.5f}"
            )
        print("\n--- WORKSPACE FILES ON DISK ---")
        for f in self.tools.list_files():
            print(f"  - {f}")
        print("\n--- COMPANY SOPs ---")
        for sop in self.sops:
            print(f"  - {sop.title} ({sop.source}): {sop.rules}")
        print(f"\nTotal Ledger Spend: ${self.db.total_spent():.5f}")


# =============================================================================
# 7. CLI ENTRYPOINT
# =============================================================================

def build_llm_from_env(force_demo: bool = False) -> BaseLLM:
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    if force_demo or not api_key:
        return MockCompanyLLM()
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").strip()
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini").strip()
    return OpenAICompatibleLLM(api_key=api_key, base_url=base_url, model=model)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Company OS — Unified Multi-Agent Organization Engine")
    parser.add_argument("--goal", type=str, default="Build a secure local CLI note-taking app", help="Goal for the AI company")
    parser.add_argument("--workspace", type=str, default="./company_workspace", help="Sandboxed workspace directory for agent files")
    parser.add_argument("--demo", action="store_true", help="Run built-in offline simulation with real file writes")
    parser.add_argument("--interactive", action="store_true", help="Enable interactive CEO approval gates with file diffs")
    parser.add_argument("--budget", type=float, default=2.0, help="Company budget cap in USD")
    parser.add_argument("--db", type=str, default="company_state.db", help="SQLite database path")
    parser.add_argument("--inspect", action="store_true", help="Print current org chart, workspace files, and SOPs")
    args = parser.parse_args()

    llm = build_llm_from_env(force_demo=args.demo)
    db_path = ":memory:" if args.demo and args.db == "company_state.db" else args.db

    if args.demo and args.workspace == "./company_workspace":
        with tempfile.TemporaryDirectory(prefix="ai_company_demo_") as tmp_ws:
            company = AICompanyOS(
                llm=llm,
                workspace_dir=tmp_ws,
                db_path=db_path,
                budget_usd=args.budget,
                interactive=args.interactive,
            )
            result = company.run_goal(args.goal)
            company.print_company_status()
            print("\n--- DEMO: SECOND RUN (REUSES TEAM + NEW SOP -> ZERO DEFECTS ON DISK) ---")
            company.run_goal("Build a hardened CLI note manager v2")
            company.db.close()
            sys.exit(0 if result["status"] == "COMPLETED" else 1)

    company = AICompanyOS(
        llm=llm,
        workspace_dir=args.workspace,
        db_path=db_path,
        budget_usd=args.budget,
        interactive=args.interactive,
    )
    if args.inspect:
        company.print_company_status()
        company.db.close()
        return

    result = company.run_goal(args.goal)
    company.print_company_status()
    company.db.close()
    sys.exit(0 if result["status"] == "COMPLETED" else 1)


if __name__ == "__main__":
    main()