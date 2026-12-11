#!/usr/bin/env python3
"""MEA 长任务模式单测：自报不信、状态只由审计推、漂移可检出。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
import sys  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))
import longtask as L  # noqa: E402


class TestLongTask(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        (base / "workspace").mkdir()
        (base / "tasks").mkdir()
        self.root_patch = mock.patch.object(L, "ROOT", base)
        self.dir_patch = mock.patch.object(L, "TASK_DIR", base / "tasks")
        self.root_patch.start()
        self.dir_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.addCleanup(self.dir_patch.stop)

    def _plan(self, target: str = "artifact.txt"):
        return [{
            "id": "s1", "title": "交付产物", "contract": "文件存在且内容含 DONE",
            "checks": [
                {"id": "c1", "kind": "text_contains", "path": target, "text": "DONE"},
                {"id": "c2", "kind": "nonempty_file", "path": target, "min_bytes": 5},
            ],
        }]

    def test_01_start_returns_fresh_context_brief(self):
        r = L.start("做一件事", plan=self._plan(), run_id="t1")
        self.assertTrue(r["ok"])
        self.assertEqual(r["round"], 1)
        self.assertNotIn("history", r)
        self.assertIn("context_rule", r)

    def test_02_self_report_never_passes_audit(self):
        L.start("做一件事", plan=self._plan(), run_id="t2")
        r = L.audit("t2", report="我已经写好了 DONE，绝对没问题")
        self.assertFalse(r["ok"])
        self.assertFalse(r["report_trusted"])
        self.assertEqual(r["report_digest"], L.C.sha256_text("我已经写好了 DONE，绝对没问题")[:12])
        self.assertEqual(L.status("t2")["round"], 0)

    def test_03_audit_passes_only_on_environment_fact(self):
        L.start("做一件事", plan=self._plan(), run_id="t3")
        (L.ROOT / "artifact.txt").write_text("real DONE\n", encoding="utf-8")
        r = L.audit("t3", report="胡说八道")
        self.assertTrue(r["ok"])
        self.assertEqual(r["verified"], ["c1", "c2"])
        self.assertFalse(r["report_trusted"])
        self.assertEqual(L.status("t3")["state"], "done")

    def test_04_drift_detected_after_verification(self):
        L.start("做一件事", plan=self._plan(), run_id="t4")
        (L.ROOT / "artifact.txt").write_text("real DONE\n", encoding="utf-8")
        L.audit("t4")
        (L.ROOT / "artifact.txt").write_text("oops\n", encoding="utf-8")
        r = L.verify("t4")
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["drift"]), 1)
        self.assertEqual(r["drift"][0]["check"], "c1")

    def test_05_plan_rejects_absolute_path_and_empty_checks(self):
        bad = [{"id": "s1", "checks": [{"id": "c1", "kind": "file_sha12",
                                       "path": "/etc/passwd", "sha12": "x"}]}]
        r = L.start("x", plan=bad, run_id="t5")
        self.assertFalse(r["ok"])
        bad2 = [{"id": "s1", "checks": []}]
        self.assertFalse(L.start("x", plan=bad2, run_id="t6")["ok"])

    def test_06_errors_are_copy_paste_actionable(self):
        """stdio 体验：AI 只拿到 JSON，错误必须给可照抄的 next/example，不许裸省略号。"""
        cases = [
            L.start("", plan=self._plan()),
            L.start("x", plan=[], run_id="e1"),
            L.brief("missing"),
            L.audit("missing"),
            L.status("missing"),
            L.verify("missing"),
        ]
        for r in cases:
            self.assertFalse(r["ok"])
            self.assertIn("next", r, f"错误缺 next: {r}")
            self.assertNotIn("...", r["next"], f"next 有省略号，AI 得猜参数: {r['next']}")
            self.assertIn("example", r, f"错误缺可照抄 example: {r}")
            self.assertIn("plan", r["example"], "example 必须是完整 start 参数")

    def test_07_multi_round_brief_only_shows_verified_facts(self):
        plan = [
            {"id": "a", "checks": [{"id": "c1", "kind": "nonempty_file",
                                    "path": "a.txt", "min_bytes": 1}]},
            {"id": "b", "checks": [{"id": "c2", "kind": "nonempty_file",
                                    "path": "b.txt", "min_bytes": 1}]},
        ]
        L.start("两轮", plan=plan, run_id="t7")
        (L.ROOT / "a.txt").write_text("x", encoding="utf-8")
        L.audit("t7", report="吹牛")
        b = L.brief("t7")
        self.assertEqual(b["round"], 2)
        self.assertIn("a.c1", b["verified_facts"])
        self.assertNotIn("history", b)
        self.assertEqual(b["subtask"]["id"], "b")


    def test_08_repeated_identical_failure_stalls(self):
        """连续 3 次同样失败（环境事实一模一样）→ 暂停，不再空转烧 token。"""
        L.start("做一件事", plan=self._plan(), run_id="t8")
        r1 = L.audit("t8", report="我改了")
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["stall"]["count"], 1)
        self.assertFalse(r1["stall"]["stalled"])

        r2 = L.audit("t8", report="我真的改了")
        self.assertEqual(r2["stall"]["count"], 2)
        self.assertFalse(r2["stall"]["stalled"])
        self.assertIn("再 1 次会暂停", r2["next"])

        r3 = L.audit("t8", report="这次肯定行")
        self.assertEqual(r3["stall"]["count"], 3)
        self.assertTrue(r3["stall"]["stalled"])
        self.assertIn("已暂停", r3["error"])
        self.assertIn("resume", r3["next"])
        self.assertEqual(L.status("t8")["state"], "stalled")

    def test_09_stalled_task_refuses_further_driving(self):
        """暂停后 brief/audit 都必须拒绝，否则卡住判定形同虚设。"""
        L.start("做一件事", plan=self._plan(), run_id="t9")
        for _ in range(L.STALL_LIMIT):
            L.audit("t9")
        for r in (L.brief("t9"), L.audit("t9")):
            self.assertFalse(r["ok"])
            self.assertTrue(r.get("stalled"))
            self.assertIn("resume", r["next"])

    def test_10_changed_environment_resets_stall_count(self):
        """环境事实变了就不是"原地打转"——计数要重置，不能拿旧账暂停人。"""
        L.start("做一件事", plan=self._plan(), run_id="t10")
        L.audit("t10")
        L.audit("t10")
        (L.ROOT / "artifact.txt").write_text("x", encoding="utf-8")  # 变了但仍不合格
        r = L.audit("t10")
        self.assertEqual(r["stall"]["count"], 1, "环境变了要重新计数")

    def test_11_resume_requires_reason_and_keeps_checks(self):
        """resume 必须写理由留痕，且不能顺手改验收条件。"""
        L.start("做一件事", plan=self._plan(), run_id="t11")
        for _ in range(L.STALL_LIMIT):
            L.audit("t11")
        before = L._load("t11")["plan"]

        r = L.resume("t11")
        self.assertFalse(r["ok"], "没写理由不许 resume")
        self.assertIn("reason=", r["next"])
        self.assertEqual(L.status("t11")["state"], "stalled")

        r2 = L.resume("t11", reason="plan 里的路径写错了，已改环境")
        self.assertTrue(r2["ok"])
        self.assertEqual(L.status("t11")["state"], "active")
        self.assertNotIn("stall", L.status("t11"))
        self.assertEqual(L._load("t11")["plan"], before, "resume 不能改验收条件")
        self.assertEqual(len(L._load("t11")["resumes"]), 1)

    def test_12_stall_fingerprint_ignores_self_report(self):
        """指纹只认环境事实——执行器换个说法不能伪装成"新问题"绕过暂停。"""
        L.start("做一件事", plan=self._plan(), run_id="t12")
        a = L.audit("t12", report="说法一")
        b = L.audit("t12", report="完全不同的说法二")
        self.assertEqual(a["stall"]["fingerprint"], b["stall"]["fingerprint"])
        self.assertEqual(b["stall"]["count"], 2)

    def test_13_passing_audit_clears_stall(self):
        """推进成功就清空卡住计数——卡住针对当前轮反复失败，不是历史总账。"""
        L.start("做一件事", plan=self._plan(), run_id="t13")
        L.audit("t13")
        L.audit("t13")
        (L.ROOT / "artifact.txt").write_text("real DONE\n", encoding="utf-8")
        r = L.audit("t13")
        self.assertTrue(r["ok"])
        self.assertNotIn("stall", L.status("t13"))


if __name__ == "__main__":
    unittest.main()
