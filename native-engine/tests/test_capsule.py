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


class TestDialectNegotiation(unittest.TestCase):
    """v10.6：胶囊记录方言/能力层，玩家端按画像协商，不做静默降级。"""

    @classmethod
    def setUpClass(cls):
        cls.result = C.seal(["core.player"], name="dialect_capsule", frames=120)
        cls.capsule = C.load(cls.result["path"]) if cls.result["ok"] else None

    @staticmethod
    def reseal(c):
        """模拟重打包：改完声明后重算 digest（绕过内容寻址这一关）。"""
        c["digest"] = C.sha256_obj({k: v for k, v in c.items() if k != "digest"})
        return c

    def test_language_recorded_and_defaulted(self):
        self.assertTrue(self.result["ok"], self.result)
        lock = self.capsule["version_lock"]
        self.assertEqual(lock["dialect"], "compatible", "种子基因无方言声明 → compatible")
        self.assertEqual(lock["capability_tier"], "core")
        r = C.verify(self.capsule)
        self.assertEqual(r["language"]["dialect"], "compatible")
        self.assertTrue(r["ok"], r["errors"])

    def test_native_source_extracts_language_contract(self):
        src = ('dialect agx-native\nscene "d":\n    quality draft\n'
               'contract:\n    budget entities 8\nfunc _update(dt):\n    var x = 1')
        self.assertEqual(C.language_requirements(src),
                         {"dialect": "agx-native", "capability_tier": "extended"})

    def test_thin_player_rejects_native_and_extended(self):
        c = copy.deepcopy(self.capsule)
        c["version_lock"]["dialect"] = "agx-native"
        c["version_lock"]["capability_tier"] = "extended"
        self.reseal(c)
        thin = {"supported_dialects": ["compatible"], "supported_tiers": ["core"]}
        r = C.verify(c, player=thin)
        self.assertFalse(r["ok"])
        self.assertTrue(any("方言" in e for e in r["errors"]), r["errors"])
        self.assertTrue(any("能力层" in e for e in r["errors"]), r["errors"])

    def test_core_only_player_rejects_extended_tier(self):
        c = copy.deepcopy(self.capsule)
        c["version_lock"]["capability_tier"] = "extended"
        self.reseal(c)
        r = C.verify(c, player={"supported_tiers": ["core"]})
        self.assertFalse(r["ok"])
        self.assertTrue(any("能力层 extended" in e for e in r["errors"]), r["errors"])
        self.assertFalse(any("方言" in e for e in r["errors"]), "compatible 不该报方言错")

    def test_old_capsule_without_language_fields_loads(self):
        c = copy.deepcopy(self.capsule)
        c["version_lock"].pop("dialect", None)
        c["version_lock"].pop("capability_tier", None)
        self.reseal(c)
        thin = {"supported_dialects": ["compatible"], "supported_tiers": ["core"]}
        r = C.verify(c, player=thin)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["language"]["dialect"], "compatible")

    def test_tamper_dialect_without_reseal_rejected(self):
        c = copy.deepcopy(self.capsule)
        c["version_lock"]["dialect"] = "agx-native"
        r = C.verify(c)
        self.assertFalse(r["ok"])
        self.assertTrue(any("摘要不符" in e for e in r["errors"]), r["errors"])

    def test_engine_capabilities_advertise_negotiation(self):
        caps = C.engine_capabilities()
        self.assertEqual(caps["supported_dialects"], ["compatible", "agx-native"])
        self.assertEqual(caps["supported_tiers"], ["core", "extended"])


if __name__ == "__main__":
    unittest.main()
