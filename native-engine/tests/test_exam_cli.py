#!/usr/bin/env python3
"""考场统一入口的回归测试——考生看到的题目清单不能比评分器少。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import exam_cli as cli  # noqa: E402
import grade_exam as ge  # noqa: E402


class TestExamCli(unittest.TestCase):
    def test_list_covers_all_games_and_briefs(self) -> None:
        text = cli.cmd_list()
        for name in ge.GAMES:
            self.assertIn(name, text)
        self.assertIn(f"共 {len(ge.GAMES)} 道题", text)
        self.assertNotIn("缺 brief", text, "评分器里的每道题都该有 brief")

    def test_brief_by_number_and_name(self) -> None:
        by_num = cli.cmd_brief("11")
        by_name = cli.cmd_brief("grid_neighbors")
        self.assertEqual(by_num, by_name)
        self.assertIn("网格邻域", by_num)

    def test_brief_rejects_unknown_key(self) -> None:
        with self.assertRaises(ValueError):
            cli.cmd_brief("nope")

    def test_grade_reference_answer_passes(self) -> None:
        answer = ROOT / "tests" / "game_exam" / "answers" / "snake.agx"
        out, rc = cli.cmd_grade(answer)
        self.assertEqual(rc, 0, out)
        self.assertIn("PASS 7/7", out)

    def test_grade_unknown_answer_name(self) -> None:
        out, rc = cli.cmd_grade(ROOT / "tools" / "exam_cli.py")
        self.assertEqual(rc, 2)
        self.assertIn("不匹配任何题目", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
