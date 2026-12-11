#!/usr/bin/env python3
"""契约自进化单测：候选要批准才生效，重复经验才升格为 check。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
import sys  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))
import contract_evolve as E  # noqa: E402


class TestContractEvolve(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.contracts = base / "contracts.json"
        self.candidates = base / "candidates.json"
        self.contracts.write_text(json.dumps({
            "schema": "agx-contracts/1",
            "patterns": [{"id": "restart-key", "name": "重开",
                          "anti_patterns": [], "checks": []}],
        }, ensure_ascii=False), encoding="utf-8")
        self.patches = [mock.patch.object(E, "CONTRACTS", self.contracts),
                        mock.patch.object(E, "CANDIDATES", self.candidates)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _issues(self, problem: str):
        return {"ok": False, "issues": [
            {"contract": "restart-key", "problem": problem, "fix": "改掉"}]}

    def test_01_record_dedup_by_content(self):
        r = E.record(self._issues("PRESS R 但认 space"), source="t")
        self.assertEqual(r["count"], 1)
        cid = r["added"][0]
        r2 = E.record(self._issues("PRESS R 但认 space"), source="t")
        self.assertEqual(r2["count"], 0)
        self.assertEqual(r2["hits"], [cid])
        self.assertEqual(E.list_candidates()["count"], 1)

    def test_02_promote_requires_explicit_approval(self):
        E.record(self._issues("PRESS R 但认 space"))
        before = self.contracts.read_text()
        self.assertEqual(E.list_candidates()["count"], 1)
        self.assertEqual(self.contracts.read_text(), before, "record 不能改契约库")
        cid = E.list_candidates()["items"][0]["id"]
        r = E.promote(cid)
        self.assertTrue(r["ok"])
        self.assertTrue(r["added_anti_pattern"])
        data = json.loads(self.contracts.read_text())
        self.assertIn("PRESS R 但认 space", data["patterns"][0]["anti_patterns"])
        self.assertEqual(E.list_candidates()["items"][0]["status"], "promoted")

    def test_03_repeat_three_times_adds_check(self):
        E.record(self._issues("重开忘了恢复镜头"))
        E.record(self._issues("重开忘了恢复镜头"))
        E.record(self._issues("重开忘了恢复镜头"))
        cid = E.list_candidates()["items"][0]["id"]
        r = E.promote(cid)
        self.assertTrue(r["added_check"])
        data = json.loads(self.contracts.read_text())
        self.assertTrue(any("复核" in c for c in data["patterns"][0]["checks"]))

    def test_04_reject_never_writes_contracts(self):
        E.record(self._issues("可能是误报"))
        before = self.contracts.read_text()
        cid = E.list_candidates()["items"][0]["id"]
        r = E.reject(cid)
        self.assertTrue(r["ok"])
        self.assertEqual(self.contracts.read_text(), before)
        self.assertEqual(E.list_candidates(status="rejected")["count"], 1)

    def test_05_promote_unknown_contract_refused(self):
        E.record({"issues": [{"contract": "不存在", "problem": "x", "fix": "y"}]})
        cid = E.list_candidates()["items"][0]["id"]
        r = E.promote(cid)
        self.assertFalse(r["ok"])
        self.assertIn("不能凭空新建契约", r["error"])

    def test_06_accepts_json_fenced_string(self):
        raw = "```json\n" + json.dumps(self._issues("文案按键不符")) + "\n```"
        r = E.record(raw)
        self.assertEqual(r["count"], 1)

    def test_07_accepts_studio_verdict_shape(self):
        """Studio 落盘是 {schema, verdict:{issues}}，必须能直接回流。"""
        studio_file = {
            "schema": "agx-review/1",
            "game": "demo",
            "model": "deepseek-chat",
            "verdict": {"ok": False, "issues": [
                {"contract": "restart-key", "problem": "HUD 写 R 但认 space", "fix": "统一"}]},
        }
        r = E.record(studio_file, source="studio")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["count"], 1)

    def test_08_accepts_bare_array(self):
        r = E.record([{"contract": "restart-key", "problem": "x", "fix": "y"}])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["count"], 1)

    def test_09_pass_items_are_flagged_not_dropped(self):
        """reviewer 把"检查通过"塞进 issues 时要打标，不能直接丢——混合型条目带真建议。"""
        r = E.record({"issues": [
            {"contract": "hud-score", "problem": "hud_text 每帧刷新，未发现问题",
             "fix": "无需修改"},
            {"contract": "pickup-score", "problem": "有防重复计分标记", "fix": "no changes needed"},
            {"contract": "restart-key", "problem": "按键名不一致", "fix": "统一成 input_r"},
        ]})
        self.assertEqual(r["count"], 3, "不丢弃，证据要留全")
        self.assertEqual(len(r["suspect_pass"]), 2, "两条通过项要被标出来")
        by_contract = {x["contract"]: x for x in E.list_candidates()["items"]}
        self.assertTrue(by_contract["hud-score"]["suspect_pass"])
        self.assertTrue(by_contract["pickup-score"]["suspect_pass"])
        self.assertFalse(by_contract["restart-key"]["suspect_pass"])

    def test_10_suspect_pass_blocked_until_forced(self):
        """打标的候选默认拒绝 promote，强行批准要显式 force。"""
        E.record({"issues": [
            {"contract": "restart-key", "problem": "未发现按键名不一致", "fix": "无需修改"}]})
        item = E.list_candidates()["items"][0]
        before = self.contracts.read_text()

        r = E.promote(item["id"])
        self.assertFalse(r["ok"])
        self.assertIn("污染契约库", r["error"])
        self.assertIn("force=true", r["next"], "失败必须给可照抄的下一步")
        self.assertEqual(self.contracts.read_text(), before, "被拦下时不能写契约库")

        r2 = E.promote(item["id"], force=True)
        self.assertTrue(r2["ok"], r2)
        self.assertIn("未发现按键名不一致",
                      json.loads(self.contracts.read_text())["patterns"][0]["anti_patterns"])

    def test_11_id_stable_regardless_of_flag(self):
        """内容寻址只认问题本身，改打标规则不能让旧候选 id 漂移。"""
        r1 = E.record({"issues": [
            {"contract": "restart-key", "problem": "同一个问题", "fix": "改"}]})
        r2 = E.record({"issues": [
            {"contract": "restart-key", "problem": "同一个问题", "fix": "改"}]})
        self.assertEqual(r1["added"], r2["hits"], "同内容必须命中同一个 id")
        self.assertEqual(E.list_candidates()["count"], 1)

    def test_12_mixed_item_keeps_real_advice(self):
        """既说没问题又提建议的混合条目：打标但保留原文，人能看见那条真建议。"""
        E.record({"issues": [{"contract": "restart-key",
                              "problem": "未发现按键名不一致，但重开没重置 started",
                              "fix": "无需修改按键名；建议重开时也重置 started"}]})
        item = E.list_candidates()["items"][0]
        self.assertTrue(item["suspect_pass"])
        self.assertIn("重置 started", item["fix"], "真建议不能被过滤掉")


if __name__ == "__main__":
    unittest.main()
