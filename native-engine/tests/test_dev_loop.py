"""自检回路门禁：dev_loop 必须按改动精准定位检查，且守住验收体系护栏。

轻量：不执行任何 cargo/门禁，只测纯函数（classify / build_plan / next_steps）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import dev_loop as dl  # noqa: E402


class TestDevLoop(unittest.TestCase):
    def test_crate_change_maps_to_check_and_tests(self):
        c = dl.classify(["crates/engine-scene/src/lib.rs"])
        self.assertEqual(c["crates"], ["engine-scene"])
        plan = dl.build_plan(c, full=False)
        names = [p["name"] for p in plan]
        self.assertIn("workspace check", names)
        self.assertIn("engine-scene tests", names)
        # 默认不构建 release、不跑渲染
        self.assertFalse(any("release" in n or "render" in n for n in names))

    def test_shader_change_triggers_render_in_full(self):
        c = dl.classify(["crates/engine-renderer/src/shaders/lighting.wgsl"])
        self.assertTrue(c["shaders"])
        names = [p["name"] for p in dl.build_plan(c, full=True)]
        self.assertIn("build release", names)
        self.assertIn("render baseline", names)

    def test_tool_change_finds_related_test(self):
        c = dl.classify(["tools/reflect.py"])
        self.assertIn("test_reflect", c["related_tests"])

    def test_guardrail_detected(self):
        c = dl.classify(["tests/test_verify_all.py"])
        self.assertEqual(c["guardrails"], ["tests/test_verify_all.py"])
        steps = dl.next_steps(c, full=True)
        self.assertTrue(any("验收体系" in s for s in steps))

    def test_agx_lang_change_triggers_exam(self):
        c = dl.classify(["crates/engine-agx/src/codegen.rs"])
        self.assertTrue(c["agx_lang"])
        names = [p["name"] for p in dl.build_plan(c, full=True)]
        self.assertIn("exam gates", names)
        self.assertIn("docs check", names)

    def test_doc_only_change_is_light(self):
        c = dl.classify(["docs/architecture.md"])
        names = [p["name"] for p in dl.build_plan(c, full=False)]
        self.assertEqual(names, ["docs check"])


if __name__ == "__main__":
    unittest.main()


class TestDevLoopMaterialContract(unittest.TestCase):
    """v5.9：材质相关改动必须在默认档触发语义体检。"""

    def test_shader_change_triggers_material_contract(self):
        c = dl.classify(["crates/engine-renderer/src/shaders/lighting.wgsl"])
        self.assertTrue(c["material_related"])
        names = [p["name"] for p in dl.build_plan(c, full=False)]
        self.assertIn("material contract", names)

    def test_material_tool_change_triggers_contract(self):
        c = dl.classify(["tools/visual_contract.py"])
        self.assertTrue(c["material_related"])
        names = [p["name"] for p in dl.build_plan(c, full=False)]
        self.assertIn("material contract", names)

    def test_unrelated_doc_change_does_not_trigger(self):
        c = dl.classify(["docs/architecture.md"])
        self.assertFalse(c["material_related"])
        names = [p["name"] for p in dl.build_plan(c, full=False)]
        self.assertNotIn("material contract", names)

    def test_full_no_duplicate_contract(self):
        c = dl.classify(["crates/engine-renderer/src/shaders/lighting.wgsl"])
        names = [p["name"] for p in dl.build_plan(c, full=True)]
        self.assertEqual(names.count("material contract"), 1)


class TestDevLoopFeedbackFixes(unittest.TestCase):
    """AI 反馈的两个边界问题。"""

    def test_arbitrary_material_path_does_not_trigger(self):
        c = dl.classify(["docs/material.md"])
        self.assertFalse(c["material_related"], "宽泛路径匹配会误触发体检")

    def test_fixture_change_triggers(self):
        c = dl.classify(["tests/fixtures/material_contract.json"])
        self.assertTrue(c["material_related"])
