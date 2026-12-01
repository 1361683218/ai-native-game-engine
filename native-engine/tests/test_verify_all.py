#!/usr/bin/env python3
"""verify_all.py 自身的可信度回归 —— 门禁不能被自己的分母或遍历方式掩盖退化。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import grade_exam as ge  # noqa: E402
import verify_all as va  # noqa: E402


class TestGateTrustworthiness(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_run = va.run

    def tearDown(self) -> None:
        va.run = self._orig_run

    @staticmethod
    def _fake_run(out: str) -> None:
        va.run = lambda *a, **k: (0, out)

    def test_exam_gate_rejects_shrunk_checkpoints(self) -> None:
        # 删几条断言后 210/210 仍"全过"——旧门禁只比通过数==总数，抓不到。
        self._fake_run(f"总计: {va.EXPECTED_GAMES}/{va.EXPECTED_GAMES} 通过, "
                       f"检查点 {va.EXPECTED_MIN_CHECKPOINTS - 1}/{va.EXPECTED_MIN_CHECKPOINTS - 1}")
        r = va.gate_exam()
        self.assertFalse(r["ok"])
        self.assertIn(str(va.EXPECTED_MIN_CHECKPOINTS), r["detail"])

    def test_exam_gate_rejects_shrunk_game_count(self) -> None:
        # 删掉一整道题后 17/17 同样骗过旧门禁。
        self._fake_run(f"总计: {va.EXPECTED_GAMES - 1}/{va.EXPECTED_GAMES - 1} 通过, "
                       f"检查点 {va.EXPECTED_MIN_CHECKPOINTS}/{va.EXPECTED_MIN_CHECKPOINTS}")
        r = va.gate_exam()
        self.assertFalse(r["ok"])
        self.assertIn(str(va.EXPECTED_GAMES), r["detail"])

    def test_exam_gate_accepts_current_exam(self) -> None:
        self._fake_run(f"总计: {va.EXPECTED_GAMES}/{va.EXPECTED_GAMES} 通过, "
                       f"检查点 {va.EXPECTED_MIN_CHECKPOINTS}/{va.EXPECTED_MIN_CHECKPOINTS}")
        r = va.gate_exam()
        self.assertTrue(r["ok"], r["detail"])

    def test_candidates_gate_detects_deleted_answer(self) -> None:
        # 旧逻辑只遍历 current，基线里有但目录里消失的答案静默跳过，
        # 通过率反而从 10/11 变成 9/10"变好看"。
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ans = d / "candidate_answers"
            ans.mkdir()
            (ans / "sample.agx").write_text('scene "x":\n', encoding="utf-8")
            bp = d / "baseline.json"
            bp.write_text(json.dumps({
                "sample": {"grade": "COMPILE_OK", "score": None, "variant": True},
                "gone": {"grade": "PASS", "score": 10, "max": 10},
            }), encoding="utf-8")
            self._fake_run(json.dumps({"ok": True}))
            r = va.gate_candidates(candidate_dir=ans, baseline_path=bp)
            self.assertFalse(r["ok"])
            self.assertTrue(any("gone" in x for x in r["regressions"]))

    def test_candidates_gate_allows_new_answer(self) -> None:
        # 新增考生答案是信息，不算退化——别把正向扩展误报成回归。
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ans = d / "candidate_answers"
            ans.mkdir()
            (ans / "newbie.agx").write_text('scene "x":\n', encoding="utf-8")
            bp = d / "baseline.json"
            bp.write_text("{}", encoding="utf-8")
            self._fake_run(json.dumps({"ok": True}))
            r = va.gate_candidates(candidate_dir=ans, baseline_path=bp)
            self.assertTrue(r["ok"], r["detail"])

    def test_candidates_gate_refuses_silent_baseline_rebuild(self) -> None:
        # 基线文件一丢就用当前状态重建，退化会被一起洗白——必须显式重建。
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ans = d / "candidate_answers"
            ans.mkdir()
            (ans / "sample.agx").write_text('scene "x":\n', encoding="utf-8")
            missing = d / "baseline.json"
            self._fake_run(json.dumps({"ok": True}))
            r = va.gate_candidates(candidate_dir=ans, baseline_path=missing)
            self.assertFalse(r["ok"])
            self.assertIn("拒绝静默重建", r["detail"])
            self.assertFalse(missing.exists(), "失败路径不应该偷偷写基线")

    def test_candidates_gate_can_explicitly_reset_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ans = d / "candidate_answers"
            ans.mkdir()
            (ans / "sample.agx").write_text('scene "x":\n', encoding="utf-8")
            bp = d / "baseline.json"
            self._fake_run(json.dumps({"ok": True}))
            r = va.gate_candidates(candidate_dir=ans, baseline_path=bp,
                                   reset_baseline=True)
            self.assertTrue(r["ok"], r["detail"])
            self.assertTrue(bp.exists())

    def test_render_gate_rejects_missing_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            r = va.gate_render_baseline(baseline_path=Path(td) / "nope.json")
            self.assertFalse(r["ok"])
            self.assertIn("丢失", r["detail"])

    def test_render_gate_rejects_shrunk_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bp = Path(td) / "baseline.json"
            bp.write_text(json.dumps(
                {f"s{i}": {} for i in range(va.EXPECTED_RENDER_CASES - 1)}),
                encoding="utf-8")
            r = va.gate_render_baseline(baseline_path=bp)
            self.assertFalse(r["ok"])
            self.assertIn("缩水", r["detail"])

    def test_bare_answers_gate_rejects_shrink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "snake.agx").write_text('scene "x":\n', encoding="utf-8")
            r = va.gate_bare_answers(answer_dir=d)
            self.assertFalse(r["ok"])
            self.assertIn("缩水", r["detail"])

    def test_bare_answers_gate_rejects_unknown_name(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name in ge.GAMES:
                (d / f"{name}.agx").write_text('scene "x":\n', encoding="utf-8")
            r = va.gate_bare_answers(answer_dir=d)
            self.assertFalse(r["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
