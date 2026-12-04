#!/usr/bin/env python3
"""游戏胶囊单测：内容寻址、篡改拒收、血缘 DAG、幂等键、边界声明。"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import capsule as C  # noqa: E402
import gene as G  # noqa: E402


class TestContentAddressing(unittest.TestCase):
    def test_full_sha256_not_truncated(self):
        h = C.sha256_text("hello")
        self.assertEqual(len(h), 64, "寻址必须完整 sha256，不用 12 位短哈希")
        self.assertEqual(h, "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824")

    def test_canonical_ignores_key_order(self):
        a = {"b": 2, "a": 1}
        b = {"a": 1, "b": 2}
        self.assertEqual(C.sha256_obj(a), C.sha256_obj(b),
                         "同内容不同键序必须同哈希")

    def test_different_content_different_hash(self):
        self.assertNotEqual(C.sha256_obj({"a": 1}), C.sha256_obj({"a": 2}))


class TestLineage(unittest.TestCase):
    def test_affected_by_gene(self):
        ln = C.Lineage({"cap1": ["g1", "g2"], "cap2": ["g2"], "cap3": ["g3"]})
        self.assertEqual(ln.affected_by("g2"), ["cap1", "cap2"])
        self.assertEqual(ln.affected_by("g3"), ["cap3"])

    def test_upstream_query(self):
        ln = C.Lineage({"cap1": ["g2", "g1"]})
        self.assertEqual(ln.upstream("cap1"), ["g2", "g1"])
        self.assertEqual(ln.upstream("missing"), [])

    def test_add_dedups_and_sorts(self):
        ln = C.Lineage()
        ln.add("cap1", ["g2", "g1", "g2"])
        self.assertEqual(ln.edges["cap1"], ["g1", "g2"])

    def test_gene_hash_excludes_certificate(self):
        g = {"source": {"update": "x"}, "contract": {}, "certificate": {"fitness": 1}}
        g2 = copy.deepcopy(g)
        g2["certificate"]["fitness"] = 99
        self.assertEqual(C.gene_hash(g), C.gene_hash(g2),
                         "基因 hash 只算 source+contract，证书变化不该改身份")


class TestSealVerify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 用种子基因真封一个胶囊（体检 ~2s，只做一次）
        cls.result = C.seal(["core.player", "core.collect", "core.hud"],
                            name="test_capsule", frames=350)
        cls.capsule = C.load(cls.result["path"]) if cls.result["ok"] else None

    def test_seal_succeeds_with_evidence(self):
        self.assertTrue(self.result["ok"], f"封印失败: {self.result}")
        self.assertEqual(len(self.result["digest"]), 64)
        self.assertEqual(self.result["fitness"], 75.0,
                         "与基因组合实验一致：三个基因组合 fitness 75")
        self.assertEqual(self.result["verdict"], "good_challenge")

    def test_four_layers_present(self):
        c = self.capsule
        for layer in ("source", "certificate", "version_lock", "lineage"):
            self.assertIn(layer, c, f"胶囊缺第 {layer} 层")

    def test_verify_clean(self):
        r = C.verify(self.capsule)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(len(r["lineage_genes"]), 3)

    def test_tamper_source_rejected(self):
        c = copy.deepcopy(self.capsule)
        c["source"] = "x" + c["source"][1:]
        r = C.verify(c)
        self.assertFalse(r["ok"])
        self.assertTrue(any("摘要不符" in e for e in r["errors"]))
        self.assertTrue(any("证书" in e for e in r["errors"]))

    def test_tamper_lineage_rejected(self):
        c = copy.deepcopy(self.capsule)
        c["lineage"]["edges"] = {}
        r = C.verify(c)
        self.assertFalse(r["ok"])
        self.assertTrue(any("血缘" in e for e in r["errors"]))

    def test_tamper_certificate_rejected(self):
        c = copy.deepcopy(self.capsule)
        c["certificate"]["fitness"] = 999
        r = C.verify(c)
        self.assertFalse(r["ok"])

    def test_idempotency_key_stable(self):
        c1 = self.capsule["certificate"]["idempotency_key"]
        c2 = C.sha256_obj({
            "source": C.sha256_text(self.capsule["source"]),
            "frames": 350,
            "engine": self.capsule["certificate"]["engine_version"],
        })
        self.assertEqual(c1, c2, "幂等键必须可复现：同输入同键")

    def test_boundary_declared(self):
        # 关键诚实边界：验证不证明价值/安全
        r = C.verify(self.capsule)
        self.assertIn("不证明游戏价值", r["boundary"])

    def test_visibility_private(self):
        # 私密模板：源码仍封在胶囊里（购买者拿到），但标记 private 不进公开索引
        with tempfile.TemporaryDirectory() as tmp:
            r = C.seal(["core.player"], name="private_capsule",
                       visibility="private", frames=350)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["visibility"], "private")


if __name__ == "__main__":
    unittest.main()
