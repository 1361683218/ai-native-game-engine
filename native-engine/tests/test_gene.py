#!/usr/bin/env python3
"""基因协议单测——结构校验 / 契约检查 / 拓扑排序 / 组合 / MCP 接入。

测试纪律：单文件跑，不串全量。python3 -m unittest tests.test_gene
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import gene as G  # noqa: E402

SCHEMA = "agx-gene/1"


def _gene(gid: str, *, provides: dict | None = None, requires: dict | None = None,
          forbids: dict | None = None, ready: str = "", update: str = "",
          scene: str = "", tags: list | None = None) -> dict:
    return {
        "schema": SCHEMA, "id": gid, "name": gid, "description": "test",
        "author": "test", "tags": tags if tags is not None else ["test"], "license": "MIT",
        "contract": {"provides": provides if provides is not None else {},
                     "requires": requires if requires is not None else {},
                     "forbids": forbids if forbids is not None else {}},
        "source": {"scene": scene, "ready": ready, "update": update},
    }


class TestValidation(unittest.TestCase):
    def test_valid_gene(self):
        g = _gene("a.b", ready="    var x = 0")
        self.assertTrue(G.validate_gene(g)["ok"])

    def test_bad_schema(self):
        g = _gene("a.b")
        g["schema"] = "wrong"
        self.assertFalse(G.validate_gene(g)["ok"])

    def test_forbids_must_be_object(self):
        g = _gene("a.b", forbids=[], ready="    var x = 0")  # 常见错误：写成数组
        result = G.validate_gene(g)
        self.assertFalse(result["ok"])
        self.assertIn("contract.forbids", " ".join(result["errors"]))

    def test_unknown_symbol_section(self):
        g = _gene("a.b", provides={"bogus": ["x"]})
        self.assertFalse(G.validate_gene(g)["ok"])

    def test_empty_source(self):
        g = _gene("a.b")
        self.assertFalse(G.validate_gene(g)["ok"])


class TestContract(unittest.TestCase):
    def test_duplicate_provider(self):
        a = _gene("a", provides={"vars": ["score"]})
        b = _gene("b", provides={"vars": ["score"]})
        r = G.check_contract([a, b])
        self.assertFalse(r["ok"])
        self.assertIn("重复占用", r["issues"][0])

    def test_missing_dependency(self):
        c = _gene("c", requires={"vars": ["nope"]})
        r = G.check_contract([c])
        self.assertFalse(r["ok"])
        self.assertIn("依赖", r["issues"][0])

    def test_forbid_conflict(self):
        a = _gene("a", provides={"vars": ["score"]})
        d = _gene("d", forbids={"vars": ["score"]})
        r = G.check_contract([a, d])
        self.assertFalse(r["ok"])
        self.assertIn("禁止", r["issues"][0])

    def test_self_forbid_is_ok(self):
        a = _gene("a", provides={"vars": ["score"]}, forbids={"vars": ["score"]})
        self.assertTrue(G.check_contract([a])["ok"])

    def test_inputs_are_engine_injected(self):
        e = _gene("e", requires={"inputs": ["input_w"]})
        self.assertTrue(G.check_contract([e])["ok"])


class TestTopoSort(unittest.TestCase):
    def test_provider_before_consumer(self):
        consumer = _gene("consumer", requires={"vars": ["score"]})
        provider = _gene("provider", provides={"vars": ["score"]})
        order = [g["id"] for g in G.topo_sort([consumer, provider])]
        self.assertEqual(order, ["provider", "consumer"])

    def test_cycle_rejected(self):
        a = _gene("a", provides={"vars": ["x"]}, requires={"vars": ["y"]})
        b = _gene("b", provides={"vars": ["y"]}, requires={"vars": ["x"]})
        with self.assertRaises(ValueError):
            G.topo_sort([a, b])


class TestAssembly(unittest.TestCase):
    def test_scene_block_has_indent(self):
        g = _gene("a", ready="    var x = 0", scene="    quality draft")
        src = G.assemble([g], "test")
        self.assertIn('scene "test":\n    quality draft', src)

    def test_empty_scene_gets_default(self):
        g = _gene("a", ready="    var x = 0")
        src = G.assemble([g], "test")
        self.assertIn('scene "test":\n    quality draft', src)

    def test_ready_and_update_keys(self):
        g = _gene("a", ready="    var x = 0", update="    var y = 1")
        src = G.assemble([g], "test")
        self.assertIn("var x = 0", src)
        self.assertIn("var y = 1", src)


class TestLibraryAndCompose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = G.GeneLibrary(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_and_list(self):
        g = _gene("core.simple", ready="    var x = 0", update="    var y = 1")
        r = self.lib.publish(g, verify=False)
        self.assertTrue(r["ok"])
        self.assertEqual(len(self.lib.list()), 1)

    def test_duplicate_publish_rejected(self):
        g = _gene("core.simple", ready="    var x = 0")
        self.lib.publish(g, verify=False)
        self.assertFalse(self.lib.publish(g, verify=False)["ok"])

    def test_overwrite(self):
        g = _gene("core.simple", ready="    var x = 0")
        self.lib.publish(g, verify=False)
        g["description"] = "updated"
        self.assertTrue(self.lib.overwrite(g, verify=False)["ok"])
        self.assertEqual(self.lib.get("core.simple")["description"], "updated")

    def test_search_by_tag_and_provides(self):
        g = _gene("core.score", provides={"vars": ["score"]},
                  tags=["score"], ready="    var x = 0")
        self.lib.publish(g, verify=False)
        self.assertEqual(len(self.lib.search(tag="score")), 1)
        self.assertEqual(len(self.lib.search(provides="vars:score")), 1)

    def test_compose_missing_gene(self):
        r = G.compose(["a", "b"], library=self.lib, verify=False)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stage"], "load")

    def test_compose_bad_contract(self):
        self.lib.publish(_gene("a", provides={"vars": ["score"]},
                               ready="    var x = 0"), verify=False)
        self.lib.publish(_gene("b", provides={"vars": ["score"]},
                               ready="    var y = 0"), verify=False)
        r = G.compose(["a", "b"], library=self.lib, verify=False)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stage"], "contract")


class TestRealGenes(unittest.TestCase):
    """公共库的真实种子基因——组合必须产出 good_challenge。"""

    def setUp(self):
        self.lib = G.GeneLibrary(ROOT / "genes")

    def test_four_seed_genes_published(self):
        ids = {g["id"] for g in self.lib.list()}
        self.assertTrue({"core.player", "core.collect", "core.hud", "core.chaser"} <= ids)

    def test_all_seeds_verified(self):
        for g in self.lib.list():
            self.assertTrue(g.get("certificate", {}).get("verified"), g["id"])

    def test_compose_produces_playable_game(self):
        r = G.compose(["core.hud", "core.collect", "core.player"],
                      name="test_combo", library=self.lib)
        self.assertTrue(r["ok"], r.get("certificate"))
        cert = r["certificate"]
        self.assertTrue(cert["verified"])
        self.assertGreaterEqual(cert["fitness"], 50)
        self.assertEqual(cert["verdict"], "good_challenge")
        self.assertTrue(cert["long_run"])

    def test_topo_order_ignores_input_order(self):
        a = G.compose(["core.hud", "core.collect", "core.player"],
                      library=self.lib, verify=False)
        b = G.compose(["core.player", "core.collect", "core.hud"],
                      library=self.lib, verify=False)
        self.assertEqual(a["order"], b["order"])
        self.assertEqual(a["order"], ["core.player", "core.collect", "core.hud"])


if __name__ == "__main__":
    unittest.main()
