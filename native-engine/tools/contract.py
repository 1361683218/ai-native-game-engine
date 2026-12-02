#!/usr/bin/env python3
"""持久契约 checklist——RSIGame 的 evolving checklist 机制。

关键洞察：每轮迭代发现的 bug/漏洞写进持久契约，不从零开始。
生成器每次必须先读契约，避免重复犯同样的错（防 DGM 式刷分作弊）。

契约条目格式：
  {"id": "cheatable_idle_farming", "rule": "...", "added_gen": 3, "hits": 5}

用法：
  from tools.contract import Contract
  c = Contract.load()
  c.add_from_regret(regret_report)
  prompt = c.as_prompt()   # 注入 generator prompt
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "projects/.evolution/contract.json"


class Contract:
    """跨轮积累的不可违反契约。"""

    def __init__(self, path: Path | None = None):
        self.path = path or DEFAULT_PATH
        self.rules: dict[str, dict[str, Any]] = {}

    @classmethod
    def load(cls, path: Path | None = None) -> "Contract":
        c = cls(path)
        if c.path.exists():
            try:
                d = json.loads(c.path.read_text(encoding="utf-8"))
                c.rules = d.get("rules", {})
            except (json.JSONDecodeError, OSError):
                pass
        return c

    def add(self, rule_id: str, rule: str, source: str = "") -> bool:
        """加一条契约；返回是否新增（已存在只累加 hits）。"""
        if rule_id in self.rules:
            self.rules[rule_id]["hits"] += 1
            self.rules[rule_id]["last_seen"] = time.time()
            return False
        self.rules[rule_id] = {"rule": rule, "added_at": time.time(),
                               "hits": 1, "source": source[:120]}
        return True

    def add_from_regret(self, report: dict[str, Any]) -> int:
        """从对抗报告里提取漏洞，变成契约。返回新增条数。"""
        n = 0
        for ex in report.get("exploits", []):
            rule_id = f"forbid_{ex['type']}"
            rule = f"{ex['detail']}。必须: {ex['fix']}"
            if self.add(rule_id, rule, "adversarial_regret"):
                n += 1
        return n

    def add_from_fitness(self, fitness: dict[str, Any]) -> int:
        """从可玩性报告的 hints 提取契约。"""
        n = 0
        for i, hint in enumerate(fitness.get("hints", [])):
            rule_id = f"fitness_hint_{hint[:40]}"
            if self.add(rule_id, hint, "playability_check"):
                n += 1
        return n

    def as_prompt(self, max_rules: int = 12) -> str:
        """给 LLM generator 的强制约束段落。"""
        if not self.rules:
            return ""
        top = sorted(self.rules.values(), key=lambda r: -r["hits"])[:max_rules]
        lines = ["【必须遵守的历史契约——以下错误以前犯过，禁止重犯】"]
        for r in top:
            lines.append(f"- {r['rule']}")
        return "\n".join(lines)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(
            {"version": 1, "rules": self.rules, "saved_at": time.time()},
            ensure_ascii=False, indent=2), encoding="utf-8")

    def __len__(self) -> int:
        return len(self.rules)


if __name__ == "__main__":
    import sys
    c = Contract.load()
    if len(sys.argv) > 1 and sys.argv[1] == "show":
        print(c.as_prompt() or "(契约为空)")
        print(f"\n共 {len(c)} 条 → {c.path}")
    else:
        print(f"契约 {len(c)} 条 → {c.path}")
