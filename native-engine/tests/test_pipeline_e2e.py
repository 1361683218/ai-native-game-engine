#!/usr/bin/env python3
"""P5 端到端验收测试：真工具链走完整工位流水线，不喂伪造证书。

每步证书字段来自真实工具返回：
  list_capabilities → gene_compose → playability_check → publish_game → pipeline.verify
跑完自动清理 run 状态与发布产物，不污染公开索引。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import pipeline as P  # noqa: E402
import pipeline_e2e as E  # noqa: E402


class TestPipelineE2E(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_run_dir = P.RUN_DIR
        P.RUN_DIR = Path(self._tmp.name)

    def tearDown(self):
        P.RUN_DIR = self._orig_run_dir
        self._tmp.cleanup()

    def _cleanup_artifacts(self, result):
        for p in result.get("cleanup", []):
            if not p:
                continue
            path = Path(p)
            if not path.is_absolute():
                path = ROOT / path
            if path.exists() and path.parent == ROOT / "capsules":
                path.unlink()

    def test_real_tool_chain_full_pipeline(self):
        r = E.run_e2e(name="e2e_unittest")
        self._cleanup_artifacts(r)
        self.assertTrue(r["ok"], f"端到端失败于 {r.get('station')}: {r.get('errors') or r.get('error')}")
        self.assertEqual(r["checked"], 4, "整链应复核 4 张证书")
        self.assertGreaterEqual(r["fitness"], 0.0)
        self.assertEqual(len(r["capsule_digest"]), 64)
        # 五步全部真实通过
        stations = [t["station"] for t in r["trace"]]
        self.assertEqual(stations, ["start", "requirement", "creation",
                                    "validation", "publishing", "verify"])
        self.assertTrue(all(t.get("ok", True) for t in r["trace"]))

    def test_run_id_derived_from_name_and_repeat_name_is_idempotent(self):
        r1 = E.run_e2e(name="e2e_repro", goal="复现性测试")
        self._cleanup_artifacts(r1)
        self.assertTrue(r1["ok"], r1)
        rid = r1["run_id"]

        # 同名重跑：幂等回断点，不重复推进，整链不被污染
        again = E.run_e2e(name="e2e_repro", goal="复现性测试")
        self._cleanup_artifacts(again)
        self.assertEqual(again["run_id"], rid)
        # 已 done 的 run 再交证书会被拒（不往 done 后追加）
        blocked = P.advance(rid, {"schema": "agx-publish/1", "digest": "a" * 64,
                                  "capsule_digest": "b" * 64, "visibility": "private",
                                  "language": {"dialect": "compatible", "capability_tier": "core"}})
        self.assertFalse(blocked["ok"], "已完成的 run 不能继续推进")
        self.assertTrue(blocked["done"])
        v = P.verify(rid)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["checked"], 4)

        # 异名是独立 run，各自完整走通，fitness 一致
        r2 = E.run_e2e(name="e2e_repro_other", goal="复现性测试")
        self._cleanup_artifacts(r2)
        self.assertTrue(r2["ok"], r2)
        self.assertNotEqual(r2["run_id"], rid)
        self.assertEqual(r1["fitness"], r2["fitness"])


if __name__ == "__main__":
    unittest.main()
