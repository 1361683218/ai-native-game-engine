#!/usr/bin/env python3
"""P3 工位状态机单测：按状态发工具、证书交接、拒绝跳工位。"""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import workstation as W  # noqa: E402
import mcp_server as M  # noqa: E402


class TestWorkstation(unittest.TestCase):
    def test_start_requires_goal(self):
        self.assertFalse(W.start("")["ok"])
        r = W.start("做一个可玩的收集游戏")
        self.assertTrue(r["ok"])
        self.assertEqual(r["state"], "requirement")
        self.assertLessEqual(len(r["tools"]), W.MAX_TOOLS_PER_STATION)

    def test_every_station_tool_exists_and_within_budget(self):
        actual = {t["name"] for t in M.TOOLS}
        for state, info in W.STATES.items():
            with self.subTest(state=state):
                self.assertLessEqual(len(info["tools"]), W.MAX_TOOLS_PER_STATION,
                                     f"{state} 工具太多，退化成一屋子工具")
                self.assertTrue(set(info["tools"]) <= actual,
                                f"{state} 引用了不存在的工具: {set(info['tools']) - actual}")

    def test_requirement_certificate_rejects_missing_fields(self):
        r = W.advance("requirement", {"goal": "x"})
        self.assertFalse(r["ok"])
        self.assertTrue(any("success_criteria" in e for e in r["errors"]), r["errors"])

    def test_full_chain_uses_certificate_as_only_input(self):
        spec = {"goal": "收集游戏", "success_criteria": ["能移动", "能计分"]}
        r1 = W.advance("requirement", spec)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["state"], "creation")
        self.assertEqual(r1["certificate"]["certificate_kind"], "spec_certificate")

        source = {"source": 'scene "d":\n    quality draft', "name": "d",
                  "spec_digest": r1["certificate"]["certificate_digest"]}
        r2 = W.advance("creation", source)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["state"], "validation")

        behavior = {"verified": True, "fitness": 75.0, "source_sha12": "abcdef123456"}
        r3 = W.advance("validation", behavior)
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(r3["state"], "publishing")

        publish = {"schema": "agx-publish/1", "digest": "a" * 64,
                   "capsule_digest": "b" * 64, "visibility": "public",
                   "language": {"dialect": "compatible", "capability_tier": "core"}}
        r4 = W.advance("publishing", publish)
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(r4["state"], "done")
        self.assertTrue(r4["done"])

    def test_cannot_jump_stations(self):
        spec = {"goal": "x", "success_criteria": ["能玩"]}
        r = W.advance("creation", spec)
        self.assertFalse(r["ok"], "规格证书不能在创作工位冒充源码证书")
        self.assertTrue(any("source" in e for e in r["errors"]), r["errors"])

    def test_certificate_digest_is_stable_and_binds_content(self):
        cert = {"goal": "x", "success_criteria": ["能玩"]}
        first, _ = W.validate_certificate("requirement", cert)
        second, _ = W.validate_certificate("requirement", dict(cert))
        self.assertEqual(first["certificate_digest"], second["certificate_digest"])
        tampered = copy.deepcopy(cert)
        tampered["success_criteria"] = ["不能玩"]
        changed, _ = W.validate_certificate("requirement", tampered)
        self.assertNotEqual(first["certificate_digest"], changed["certificate_digest"])

    def test_every_station_has_actionable_turn_reminder(self):
        """每工位带一句短提醒（借鉴 CC turnReminder），且不空、不重复 instruction。"""
        for state, info in W.STATES.items():
            with self.subTest(state=state):
                reminder = info.get("turn_reminder", "")
                self.assertIsInstance(reminder, str)
                self.assertTrue(reminder.strip(), f"{state} 缺 turn_reminder")
                self.assertLessEqual(len(reminder), 80, "提醒要短，每轮可注入")
                self.assertNotEqual(reminder, info["instruction"])
        view = W.tools_for("creation")
        self.assertEqual(view["turn_reminder"], W.STATES["creation"]["turn_reminder"])

    def test_mcp_dispatch(self):
        r = M.handle_tool("workstation", {"action": "start", "goal": "收集游戏"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["state"], "requirement")
        r2 = M.handle_tool("workstation", {"action": "tools", "state": "publishing"})
        self.assertTrue(r2["ok"], r2)
        self.assertIn("publish_game", r2["tools"])


if __name__ == "__main__":
    unittest.main()
