#!/usr/bin/env python3
"""引导式对话协议 —— AI 主动问第一个问题，把"想清楚"的负担接过来。

用户洞察：stdio 设计不能跟别的 IDE 一样（空白输入框等用户想），
大部分人思考不能想那么远，第一个问题最好 AI 主动问。

设计原则：
1. AI 先开口，且问的是**封闭选择题**（认知负担最低，比"你想做什么游戏"好答得多）
2. 每轮只问一个；下一问由上一答决定（状态机，不是固定问卷）
3. 确定性状态机，不调 LLM——LLM 慢且不稳（端到端 trial 两次超时的教训）
4. 用户随时可说"直接做"/"随便"跳过引导，不强制
5. 收敛产出结构化 spec + brief 文本，无缝接 game_maker.make_game(brief)

用法：
  from tools.guide import Guide
  g = Guide()
  q = g.first_question()          # AI 主动问的第一个问题
  g.answer(q["options"][0]["id"]) # 用户答
  while not g.done():
      q = g.next_question()
      g.answer(...)
  spec = g.spec()                 # 结构化规格
  brief = g.brief()               # 喂给 make_game
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


# 问题库：每个问题带 id、题干、选项(带 next 分支)。
# 选项的 genes 提示该答案倾向用哪些基因，收敛时拼进 brief。
QUESTIONS: dict[str, dict[str, Any]] = {
    "core_loop": {
        "ask": "先不用想细节——你想要哪种「玩的感觉」？",
        "hint": "选一个最接近的就行，后面还能改",
        "options": [
            {"id": "collect", "label": "到处跑着捡东西", "desc": "轻松、有即时奖励",
             "genes": ["core.player", "core.collect", "core.hud"]},
            {"id": "dodge", "label": "躲开追我的东西", "desc": "紧张、有压力",
             "genes": ["core.player", "core.chaser", "core.hud"]},
            {"id": "survive", "label": "边捡边躲，撑得越久越好", "desc": "有挑战、有目标",
             "genes": ["core.player", "core.collect", "core.chaser", "core.hud"]},
            {"id": "free", "label": "我脑子里已有具体想法", "desc": "直接说，AI 来做",
             "genes": [], "next": "freeform"},
        ],
    },
    "pace": {
        "ask": "节奏想要快一点还是慢一点？",
        "hint": "这决定移动速度和敌人追击强度",
        "options": [
            {"id": "chill", "label": "慢悠悠，看风景", "desc": "速度慢、压力小"},
            {"id": "normal", "label": "刚刚好", "desc": "默认值"},
            {"id": "fast", "label": "紧张刺激", "desc": "速度快、敌人追得紧"},
        ],
    },
    "feedback": {
        "ask": "你希望屏幕上直接看到什么？",
        "hint": "不确定的话选「分数」就对了",
        "options": [
            {"id": "score", "label": "分数", "desc": "最直观的反馈"},
            {"id": "score_hp", "label": "分数 + 血量", "desc": "有输赢压力"},
            {"id": "color", "label": "不要文字，用颜色变化", "desc": "更含蓄的表达"},
        ],
    },
    "extra": {
        "ask": "再加一个小花样？（可选，跳过也行）",
        "hint": "这些都基于现成玩法积木，能稳定跑",
        "options": [
            {"id": "powerup", "label": "加个加速道具", "desc": "吃到短暂加速"},
            {"id": "levels", "label": "分几关，越来越难", "desc": "有推进感"},
            {"id": "none", "label": "不用了，就这样", "desc": "保持简单"},
        ],
    },
}

# 答案 → 下一问（None = 收敛）。这是"状态机"而非固定问卷的关键。
NEXT: dict[str, str | None] = {
    "core_loop": "pace",
    "pace": "feedback",
    "feedback": "extra",
    "extra": None,
    "freeform": None,
}

SKIP_WORDS = {"直接做", "随便", "都行", "你来定", "skip", "auto", "默认"}

# 单一数据源：优先从 JSON 读（Rust Studio 桌面端也读同一份），读不到才用内嵌兜底。
# 这样 egui 界面 / MCP 工具 / 本地 UI 的引导问题永不漂移。
_GUIDE_JSON = ROOT / "agx" / "guide_questions.json"
if _GUIDE_JSON.exists():
    try:
        _data = json.loads(_GUIDE_JSON.read_text(encoding="utf-8"))
        if _data.get("schema") == "agx-guide/1":
            QUESTIONS = _data["questions"]
            NEXT = _data["next"]
            SKIP_WORDS = set(_data["skip_words"])
    except (json.JSONDecodeError, OSError, KeyError):
        pass  # 文件坏了也不崩，用内嵌兜底


class Guide:
    """引导对话状态机：AI 主动问 → 用户答 → 下一问 → 收敛成 brief。"""

    def __init__(self, initial_brief: str | None = None):
        self.answers: dict[str, str] = {}
        self.freeform = initial_brief or ""
        self._stage: str | None = None

    def first_question(self) -> dict[str, Any]:
        """AI 主动发起的第一个问题——不是开放题，是带选项的封闭题。"""
        self._stage = "core_loop"
        return self._question_payload("core_loop")

    def next_question(self) -> dict[str, Any] | None:
        """取当前待答问题。answer() 已自动推进 stage，这里只读取不推进。
        返回 None 表示收敛完成；stage=None 且还没答过时返回第一问。"""
        if self._stage is None:
            if not self.answers and not self.freeform:
                return self.first_question()
            return None
        if self._stage == "freeform":
            return {"id": "freeform", "ask": "那就直接说说你脑子里的游戏吧——一句话就行",
                    "hint": "", "options": [], "progress": "?"}
        return self._question_payload(self._stage)

    def _question_payload(self, qid: str) -> dict[str, Any]:
        q = QUESTIONS[qid]
        return {
            "id": qid,
            "ask": q["ask"],
            "hint": q["hint"],
            "options": [{"id": o["id"], "label": o["label"], "desc": o["desc"]}
                        for o in q["options"]],
            "progress": self._progress(qid),
        }

    def _progress(self, qid: str) -> str:
        order = ["core_loop", "pace", "feedback", "extra"]
        return f"{order.index(qid) + 1}/{len(order)}"

    def answer(self, value: str) -> dict[str, Any]:
        """用户答。可以是选项 id，也可以是自然语言；跳过词直接收敛。"""
        v = value.strip()
        if v in SKIP_WORDS:
            self._stage = None
            return {"ok": True, "status": "skipped", "brief": self.brief()}
        if self._stage is None or self._stage == "freeform":
            self.freeform = v
            self._stage = None
            return {"ok": True, "status": "freeform", "brief": self.brief()}
        q = QUESTIONS.get(self._stage)
        if not q:
            return {"ok": False, "error": "没有待回答的问题"}
        valid = {o["id"]: o for o in q["options"]}
        if v not in valid:
            # 自然语言答案也接受：作为该问题的自由文本，继续下一问
            self.answers[self._stage] = v
        else:
            self.answers[self._stage] = v
            if valid[v].get("next") == "freeform":
                self._stage = "freeform"
                return {"ok": True, "status": "need_freeform",
                        "ask": "那就直接说说你脑子里的游戏吧——一句话就行"}
        # 答完自动推进到下一问——UI 只需 answer() 后 next_question() 取当前问题
        self._stage = NEXT.get(self._stage)
        return {"ok": True, "status": "answered", "answer": v}

    def done(self) -> bool:
        # freeform 是"等用户输入具体想法"的中间态，不算完成
        return self._stage is None and bool(self.freeform or self.answers)

    def spec(self) -> dict[str, Any]:
        """结构化规格——给 AI 看的，比一句话 brief 更可组合。"""
        s = dict(self.answers)
        if self.freeform:
            s["freeform"] = self.freeform
        genes: set[str] = set()
        for qid, val in self.answers.items():
            q = QUESTIONS.get(qid, {})
            for o in q.get("options", []):
                if o["id"] == val:
                    genes.update(o.get("genes", []))
        s["suggested_genes"] = sorted(genes)
        return s

    def brief(self) -> str:
        """收敛成一句话 brief，直接喂给 game_maker.make_game(brief)。"""
        if self.freeform:
            return self.freeform
        a = self.answers
        parts: list[str] = []
        loop = a.get("core_loop", "collect")
        loop_desc = {
            "collect": "到处跑着捡东西得分",
            "dodge": "躲避追踪我的敌人",
            "survive": "边捡东西边躲避敌人",
        }.get(loop, "跑动收集")
        parts.append(loop_desc)
        pace = {"chill": "节奏舒缓", "fast": "节奏紧张快速"}.get(a.get("pace", ""), "")
        if pace:
            parts.append(pace)
        fb = a.get("feedback", "score")
        if fb == "score_hp":
            parts.append("显示分数和血量")
        elif fb == "score":
            parts.append("屏幕显示分数")
        elif fb == "color":
            parts.append("用颜色变化反馈，不要文字")
        extra = a.get("extra", "none")
        if extra == "powerup":
            parts.append("有加速道具")
        elif extra == "levels":
            parts.append("分关卡逐渐变难")
        return "，".join(parts) + "的 3D 小游戏"


def guided_brief(interact) -> str:
    """给 UI 用的完整流程：调 interact(question) → 返回用户答案。"""
    g = Guide()
    q = g.first_question()
    while q:
        answer = interact(q)
        r = g.answer(answer)
        if r.get("status") == "need_freeform":
            r = g.answer(interact({"id": "freeform", "ask": r["ask"], "options": []}))
        if r.get("status") == "skipped":
            break
        q = g.next_question()
    return g.brief()


def _cli() -> None:
    """命令行演示：证明第一个问题由 AI 主动问。"""
    import sys
    g = Guide()
    print(f"AI: {g.first_question()['ask']}")
    print(json.dumps(g.spec(), ensure_ascii=False, indent=2))
    print("AI: 下一个问题由你的答案决定（见 next_question）")


if __name__ == "__main__":
    _cli()
