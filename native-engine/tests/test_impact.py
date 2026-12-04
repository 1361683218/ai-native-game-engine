#!/usr/bin/env python3
"""影响分析层单测：图构建 / 直接依赖等价 grep / 传递闭包 / 枢纽剪枝。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import impact as I  # noqa: E402


class TestImpact(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = I.build_graph()

    def test_graph_has_real_edges(self):
        # 图不能是空的，也不能把标准库当节点（否则入度爆炸）
        self.assertGreater(len(self.graph), 20)
        self.assertNotIn("tool:pathlib", {q for v in self.graph.values() for q in v},
                         "标准库不该建边")
        self.assertIn("tool:mcp_server", {q for v in self.graph.values() for q in v})

    def test_node_id_mapping_matches_devloop(self):
        self.assertEqual(I.node_id("tests/test_gene.py"), "test:test_gene")
        self.assertEqual(I.node_id("tools/gene.py"), "tool:gene")
        self.assertEqual(I.node_id("crates/engine-agx/src/vm.rs"), "crate:engine-agx")
        self.assertEqual(I.node_id("docs/gene_protocol.md"), "doc:gene_protocol.md")

    def test_direct_equals_old_grep_for_playability(self):
        # 等价回归：旧机制 grep "import playability|from playability" 找到的 3 个测试
        r = I.impacted(self.graph, ["tools/playability.py"], include_indirect=False)
        self.assertEqual(set(r["tests"]), {"test:test_adversarial",
                                           "test:test_evolution_honesty",
                                           "test:test_playability"})

    def test_no_substring_false_positive(self):
        # 旧 grep 的已知缺陷：grep "import gene" 会误匹配 "import impact"；
        # AST 精确解析不该把 test_impact 算成 gene 的依赖者。
        r = I.impacted(self.graph, ["tools/gene.py"], include_indirect=False)
        self.assertNotIn("test:test_impact", r["tests"],
                         "AST 解析不能像 grep 那样子串误匹配")

    def test_transitive_superset_of_direct(self):
        # 传递模式至少覆盖直接依赖，且受枢纽剪枝约束不爆炸。
        # 传递的增量收益由 test_synthetic_graph_transitive 精确验证。
        direct = I.impacted(self.graph, ["tools/playability.py"], include_indirect=False)
        full = I.impacted(self.graph, ["tools/playability.py"])
        self.assertIn("test:test_playability", direct["tests"])
        self.assertTrue(set(direct["tests"]) <= set(full["tests"]),
                        "传递结果必须包含直接依赖")
        # 枢纽剪枝：不能退化到全量（27 个测试）
        self.assertLessEqual(len(full["tests"]), 8)

    def test_hub_pruning_prevents_full_scan(self):
        # 关键纪律：改单个工具不能退化成全量测试
        r = I.impacted(self.graph, ["tools/gene.py"])
        self.assertLessEqual(len(r["tests"]), 5,
                             "枢纽剪枝后不该波及几十个测试")
        self.assertIn("tool:mcp_server", r["hubs_trimmed"],
                      "mcp_server 应被识别为枢纽")

    def test_hub_itself_change_runs_all_its_tests(self):
        # 枢纽本身改动时，必须覆盖它的所有测试（不能错误剪掉自己）
        r = I.impacted(self.graph, ["tools/mcp_server.py"])
        self.assertGreaterEqual(len(r["tests"]), 10)
        self.assertIn("test:test_mcp", r["tests"])

    def test_synthetic_graph_transitive(self):
        # 合成图验证传递逻辑本身：a→b→c，改 a 应波及 c
        g = {"test:c": {"tool:b"}, "tool:b": {"tool:a"}, "tool:a": set()}
        r = I.impacted(g, ["tool:a"], include_indirect=True, hub_threshold=99)
        self.assertEqual(set(r["affected"]), {"tool:b", "test:c"})
        self.assertEqual(r["depth"]["test:c"], 2)


if __name__ == "__main__":
    unittest.main()
