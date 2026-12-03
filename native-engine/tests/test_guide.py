#!/usr/bin/env python3
"""引导式对话协议单测——AI 主动问、封闭选择题、状态机收敛、跳过。

测试纪律：单文件跑，不串全量。python3 -m unittest discover -s tests -p test_guide.py
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import guide as G  # noqa: E402
import mcp_server as mcp  # noqa: E402


class TestGuideProtocol(unittest.TestCase):
    def test_ai_asks_first_question(self):
        g = G.Guide()
        q = g.first_question()
        self.assertIn("ask", q)
        self.assertGreaterEqual(len(q["options"]), 2,
                                "第一问必须是带选项的封闭题，不是开放输入框")
        self.assertEqual(q["progress"], "1/4")

    def test_options_have_labels_and_desc(self):
        g = G.Guide()
        for o in g.first_question()["options"]:
            self.assertIn("id", o)
            self.assertIn("label", o)
            self.assertIn("desc", o)

    def test_answer_advances_stage(self):
        g = G.Guide()
        g.first_question()
        g.answer("dodge")
        q = g.next_question()
        self.assertEqual(q["id"], "pace", "答完自动进下一问")
        self.assertEqual(q["progress"], "2/4")

    def test_full_convergence(self):
        g = G.Guide()
        q = g.first_question()
        while q:
            g.answer({
                "core_loop": "dodge", "pace": "fast",
                "feedback": "score_hp", "extra": "none",
            }[q["id"]])
            q = g.next_question()
        self.assertTrue(g.done())
        brief = g.brief()
        self.assertIn("躲", brief)
        self.assertIn("血量", brief)
        self.assertIn("3D", brief)

    def test_suggested_genes_match_loop(self):
        g = G.Guide()
        g.first_question()
        for ans in ["dodge", "fast", "score", "none"]:
            g.answer(ans)
            g.next_question()
        genes = g.spec()["suggested_genes"]
        self.assertIn("core.chaser", genes, "躲避玩法应建议追踪敌人基因")
        self.assertIn("core.player", genes)

    def test_skip_words(self):
        for word in G.SKIP_WORDS:
            g = G.Guide()
            g.first_question()
            r = g.answer(word)
            self.assertEqual(r["status"], "skipped")
            self.assertTrue(g.brief())

    def test_freeform_when_has_idea(self):
        g = G.Guide()
        g.first_question()
        r = g.answer("free")
        self.assertEqual(r["status"], "need_freeform")
        self.assertFalse(g.done(), "等用户输入具体想法前不算完成")
        r = g.answer("太空射击打外星人")
        self.assertEqual(r["status"], "freeform")
        self.assertEqual(g.brief(), "太空射击打外星人")

    def test_natural_language_answer_accepted(self):
        g = G.Guide()
        g.first_question()
        r = g.answer("我想做个跑酷的")
        self.assertEqual(r["status"], "answered", "自然语言也接受，不强迫点选项")

    def test_guided_brief_helper(self):
        answers = iter(["collect", "chill", "score", "none"])
        result = G.guided_brief(lambda q: next(answers))
        self.assertIn("捡东西", result)


class TestSingleSource(unittest.TestCase):
    """Python / MCP / Rust Studio 共用同一份问题 JSON——防止跨语言漂移。"""

    def test_python_reads_shared_json(self):
        data = json.loads((ROOT / "agx" / "guide_questions.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "agx-guide/1")
        self.assertEqual(list(G.QUESTIONS.keys()), list(data["questions"].keys()))
        self.assertEqual(G.NEXT, data["next"])
        self.assertEqual(G.SKIP_WORDS, set(data["skip_words"]))

    def test_first_question_matches_json(self):
        data = json.loads((ROOT / "agx" / "guide_questions.json").read_text(encoding="utf-8"))
        self.assertEqual(G.QUESTIONS["core_loop"]["ask"],
                         data["questions"]["core_loop"]["ask"])


class TestGuideMCP(unittest.TestCase):
    def test_mcp_tools_registered(self):
        names = {t["name"] for t in mcp.TOOLS}
        self.assertIn("guide_start", names)
        self.assertIn("guide_answer", names)
        self.assertIn("guide", mcp.TOOL_GROUPS)

    def test_mcp_full_flow(self):
        r = mcp.handle_tool("guide_start", {})
        self.assertEqual(r["status"], "asking")
        self.assertIn("ask", r["question"])
        for ans in ["survive", "normal", "score", "none"]:
            r = mcp.handle_tool("guide_answer", {"answer": ans})
        self.assertEqual(r["status"], "done")
        self.assertIn("brief", r)
        self.assertIn("suggested_genes", r)

    def test_mcp_initial_brief_skips(self):
        r = mcp.handle_tool("guide_start", {"initial_brief": "一个太空射击"})
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["brief"], "一个太空射击")

    def test_mcp_answer_without_start(self):
        # 先清空 session，确保测的是无 session 路径
        mcp._guide_session = None
        r = mcp.handle_tool("guide_answer", {"answer": "x"})
        self.assertFalse(r["ok"])


if __name__ == "__main__":
    unittest.main()
