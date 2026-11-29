"""Run the backtest with judgments written in a Claude session instead of API calls.

Pass 1 (`collect`): run the backtest; every prompt an agent would send is
written to prompts.jsonl and the agent abstains. Pass 2 (`replay`): the same
run reads answers.json ({prompt_id: {"signal", "confidence", "reasoning"}});
a prompt with no answer still abstains. The prompts are the app's own blind
prompts (no ticker, name or dates), so the judge sees what the API would.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def prompt_id(system: str, user: str) -> str:
    return hashlib.sha256((system + "\x00" + user).encode()).hexdigest()[:16]


class SessionLLM:
    model = "claude-session"

    def __init__(self, workdir: Path) -> None:
        self.dir = Path(workdir)
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / "answers.json"
        self.answers = json.loads(path.read_text()) if path.exists() else {}
        self.pending: dict[str, dict] = {}

    def complete(self, system: str, user: str) -> str:
        pid = prompt_id(system, user)
        if pid in self.answers:
            return json.dumps(self.answers[pid])
        self.pending.setdefault(pid, {"id": pid, "system": system, "user": user})
        raise RuntimeError(f"no session answer for prompt {pid}")

    def write_pending(self) -> int:
        with open(self.dir / "prompts.jsonl", "w") as f:
            for p in self.pending.values():
                f.write(json.dumps(p, ensure_ascii=False) + "\n")
        return len(self.pending)
