#!/usr/bin/env python3
"""P5 工位流水线单测：真血缘绑定、断点续跑、整链复核、内容寻址。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402
import mcp_server as M  # noqa: E402
import pipeline as P  # noqa: E402
import workstation as W  # noqa: E402


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_run_dir = P.RUN_DIR
        P.RUN_DIR = Path(self._tmp.name)

    def tearDown(self):
        P.RUN_DIR = self._orig_run_dir
        self._tmp.cleanup()

    def _run_id(self, goal="做一个收集游戏"):
        r = P.start(goal)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["state"], "requirement")
        return r["run_id"]

    def _pass_requirement(self, rid, goal="x"):
        return P.advance(rid, {"goal": goal, "success_criteria": ["能玩", "能计分"]})

    def _pass_creation(self, rid, spec_digest, src='scene "d":\n    quality draft'):
        return P.advance(rid, {"source": src, "name": "d", "spec_digest": spec_digest})

    def _pass_validation(self, rid, src):
        return P.advance(rid, {"verified": True, "fitness": 75.0,
                               "source_sha12": C.sha256_text(src)[:12]})

    def _pass_publishing(self, rid):
        return P.advance(rid, {"schema": "agx-publish/1", "digest": "a" * 64,
                               "capsule_digest": "b" * 64, "visibility": "public",
                               "language": {"dialect": "compatible", "capability_tier": "core"}})

    def test_full_chain_and_verify(self):
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        self.assertTrue(r1["ok"], r1)
        r2 = self._pass_creation(rid, r1["certificate"]["certificate_digest"])
        self.assertTrue(r2["ok"], r2)
        src = 'scene "d":\n    quality draft'
        r3 = self._pass_validation(rid, src)
        self.assertTrue(r3["ok"], r3)
        r4 = self._pass_publishing(rid)
        self.assertTrue(r4["ok"], r4)
        self.assertTrue(r4["done"])
        v = P.verify(rid)
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["verified"])
        self.assertEqual(v["checked"], 4)

    def test_fake_spec_digest_rejected(self):
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        self.assertTrue(r1["ok"])
        fake = self._pass_creation(rid, "0" * 64)
        self.assertFalse(fake["ok"], "格式对但内容假的 spec_digest 必须拒收")
        self.assertTrue(any("spec_digest 未指向" in e for e in fake["errors"]), fake["errors"])
        self.assertEqual(P.status(rid)["passed"], ["requirement"], "失败不污染已通过工位")

    def test_fake_source_sha12_rejected(self):
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        src = 'scene "d":\n    quality draft'
        r2 = self._pass_creation(rid, r1["certificate"]["certificate_digest"], src)
        self.assertTrue(r2["ok"])
        fake = P.advance(rid, {"verified": True, "fitness": 75.0, "source_sha12": "1" * 12})
        self.assertFalse(fake["ok"])
        self.assertTrue(any("source_sha12 未指向" in e for e in fake["errors"]), fake["errors"])

    def test_resume_from_breakpoint(self):
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        bad = self._pass_creation(rid, "0" * 64)
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["resumable"])
        again = P.start("做一个收集游戏")
        self.assertEqual(again["run_id"], rid, "同 goal 重开幂等，回到断点")
        self.assertEqual(P.status(rid)["passed"], ["requirement"])
        good = self._pass_creation(rid, r1["certificate"]["certificate_digest"])
        self.assertTrue(good["ok"], good)
        self.assertEqual(P.status(rid)["state"], "validation")

    def test_verify_detects_tampered_certificate(self):
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        self.assertTrue(r1["ok"])
        run = P._load(rid)
        run["history"][0]["certificate"]["success_criteria"] = ["被改了"]
        (P.RUN_DIR / f"{rid}.json").write_text(
            json.dumps(run, ensure_ascii=False), encoding="utf-8")
        v = P.verify(rid)
        self.assertFalse(v["ok"])
        self.assertTrue(any("证书内容被改" in e for e in v["errors"]), v["errors"])

    def test_run_id_content_addressed_and_idempotent(self):
        rid1 = self._run_id("同一个目标")
        rid2 = self._run_id("同一个目标")
        self.assertEqual(rid1, rid2)
        self.assertNotEqual(rid1, self._run_id("另一个目标"))
        self.assertEqual(len(rid1), 12)

    def test_publishing_rejects_without_behavior(self):
        rid = self._run_id()
        # 构造一个直接到 publishing 的 run（跳过中间工位）
        run = P._load(rid)
        run["state"] = "publishing"
        (P.RUN_DIR / f"{rid}.json").write_text(
            json.dumps(run, ensure_ascii=False), encoding="utf-8")
        r = self._pass_publishing(rid)
        self.assertFalse(r["ok"])
        self.assertTrue(any("行为证书" in e for e in r["errors"]), r["errors"])

    def test_failure_carries_actionable_diagnosis(self):
        """失败返回带上游真值/工具集/修复动作，AI 一跳自愈，不必查 status/tools。"""
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        want = r1["certificate"]["certificate_digest"]
        bad = self._pass_creation(rid, "0" * 64)
        self.assertFalse(bad["ok"])
        d = bad["diagnosis"]
        self.assertEqual(d["certificate_kind"], "source_certificate")
        self.assertIn("spec_digest", d["required_fields"])
        self.assertEqual(d["expected_links"]["spec_digest"], want, "给出上游真值")
        self.assertTrue(any(want in h for h in d["fix_hints"]), "修复提示带真值")
        self.assertEqual(d["tools"], W.tools_for("creation")["tools"], "工具集真实可用")
        self.assertIn("pipeline(action='advance'", bad["retry"])

    def test_ai_self_heals_full_chain_from_diagnosis(self):
        """模拟 AI：故意填错 → 读诊断 → 按真值修正 → 走完全链 → verify 通过。"""
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        spec_digest = r1["certificate"]["certificate_digest"]

        # AI 填错 digest → 失败
        bad = self._pass_creation(rid, "0" * 64)
        self.assertFalse(bad["ok"])
        # AI 只读失败返回（不查 status/tools）就能修正
        fixed_digest = bad["diagnosis"]["expected_links"]["spec_digest"]
        self.assertEqual(fixed_digest, spec_digest)
        r2 = self._pass_creation(rid, fixed_digest)
        self.assertTrue(r2["ok"], r2)
        src = 'scene "d":\n    quality draft'
        r3 = self._pass_validation(rid, src)
        self.assertTrue(r3["ok"])
        r4 = self._pass_publishing(rid)
        self.assertTrue(r4["done"])
        self.assertTrue(P.verify(rid)["ok"])

    def test_done_run_rejects_further_advance(self):
        """已完成的 run 不能再交证书——否则往 done 后追加，破坏整链顺序。"""
        rid = self._run_id()
        r1 = self._pass_requirement(rid)
        r2 = self._pass_creation(rid, r1["certificate"]["certificate_digest"])
        src = 'scene "d":\n    quality draft'
        r3 = self._pass_validation(rid, src)
        self.assertTrue(r3["ok"])
        r4 = self._pass_publishing(rid)
        self.assertTrue(r4["done"])
        extra = self._pass_publishing(rid)
        self.assertFalse(extra["ok"])
        self.assertTrue(extra["done"])
        self.assertIn("已完成", extra["error"])
        # 整链仍可复核，history 没被污染
        v = P.verify(rid)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["checked"], 4)

    def test_recover_reports_only_stale_unfinished_runs(self):
        """孤儿检测：只报非 done 且超时的 run，排除活跃和已完成。"""
        import json as _json
        import time as _time

        def pass_all(rid):
            r1 = self._pass_requirement(rid)
            src = 'scene "d":\n    quality draft'
            self._pass_creation(rid, r1["certificate"]["certificate_digest"], src)
            self._pass_validation(rid, src)
            self._pass_publishing(rid)

        orphan = self._run_id("孤儿目标")
        r1 = self._pass_requirement(orphan)
        run = P._load(orphan)
        run["updated_at"] = int(_time.time()) - 7200
        (P.RUN_DIR / f"{orphan}.json").write_text(
            _json.dumps(run, ensure_ascii=False), encoding="utf-8")

        active = self._run_id("活跃目标")
        done = self._run_id("完成目标")
        pass_all(done)

        r = P.recover()
        self.assertTrue(r["ok"])
        self.assertEqual(r["scanned"], 3)
        ids = [o["run_id"] for o in r["orphans"]]
        self.assertEqual(ids, [orphan])
        o = r["orphans"][0]
        self.assertEqual(o["state"], "creation")
        self.assertEqual(o["passed"], ["requirement"])
        self.assertEqual(o["expected_links"]["spec_digest"],
                         r1["certificate"]["certificate_digest"])
        self.assertEqual(o["turn_reminder"], W.tools_for("creation")["turn_reminder"])
        self.assertIn("status", o["resume"])
        self.assertNotIn(active, ids)
        self.assertNotIn(done, ids)

    def test_recover_custom_idle_threshold(self):
        """阈值可调：把 run 调到 10 秒前，只有阈值 < 10 才算孤儿。"""
        import json as _json
        import time as _time
        rid = self._run_id("阈值目标")
        run = P._load(rid)
        run["updated_at"] = int(_time.time()) - 10
        (P.RUN_DIR / f"{rid}.json").write_text(
            _json.dumps(run, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(P.recover(idle_seconds=3600)["orphan_count"], 0)
        self.assertEqual(P.recover(idle_seconds=5)["orphan_count"], 1)

    def test_failure_and_status_carry_turn_reminder(self):
        rid = self._run_id()
        bad = P.advance(rid, {"goal": "x"})  # 缺 success_criteria
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["turn_reminder"], W.tools_for("requirement")["turn_reminder"])
        s = P.status(rid)
        self.assertEqual(s["turn_reminder"], W.tools_for("requirement")["turn_reminder"])

    def test_mcp_dispatch(self):
        r = M.handle_tool("pipeline", {"action": "start", "goal": "MCP 流水线"})
        self.assertTrue(r["ok"], r)
        rid = r["run_id"]
        s = M.handle_tool("pipeline", {"action": "status", "run": rid})
        self.assertTrue(s["ok"], s)
        self.assertEqual(s["state"], "requirement")
        v = M.handle_tool("pipeline", {"action": "verify", "run": rid})
        self.assertTrue(v["ok"], v)
        rec = M.handle_tool("pipeline", {"action": "recover"})
        self.assertTrue(rec["ok"], rec)
        self.assertIn("orphans", rec)


if __name__ == "__main__":
    unittest.main()
