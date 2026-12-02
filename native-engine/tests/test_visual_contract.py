"""材质视觉契约闭环：引擎内置"对的材质长什么样"，AI 不用写 expect。

fixture 来自真实渲染：ai_material_fixed.png（4/4 正确）、ai_material_out.png
（brick 退化为纯灰）。阈值从黄金图提取，不是拍脑袋。

轻量：纯 Pillow 读 PNG + 统计，不启动引擎。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402
from visual_contract import CONTRACTS, verify_visuals  # noqa: E402

SCENE = Path("/tmp/ai_material_scene.json")
FIXED = Path("/tmp/ai_material_fixed.png")
BROKEN = Path("/tmp/ai_material_out.png")


@unittest.skipUnless(SCENE.exists() and FIXED.exists() and BROKEN.exists(), "缺渲染 fixture")
class TestVisualContract(unittest.TestCase):
    def setUp(self):
        self.scene = json.loads(SCENE.read_text())

    def test_all_contracts_declared(self):
        for mat in ("marble", "brick", "wood", "terrazzo"):
            self.assertIn(mat, CONTRACTS)
            self.assertTrue(CONTRACTS[mat], f"{mat} 契约不能为空")

    def test_fixed_scene_passes_all(self):
        r = verify_visuals(self.scene, FIXED)
        self.assertTrue(r["ok"], str(r["failures"]))
        self.assertEqual(r["checked"], 4)
        self.assertEqual(r["failed"], 0)

    def test_regression_caught_without_expect(self):
        """核心：AI 不写任何 expect，引擎自己抓到 brick 退化。"""
        r = verify_visuals(self.scene, BROKEN)
        self.assertFalse(r["ok"])
        self.assertEqual(r["failed"], 1)
        f = r["failures"][0]
        self.assertEqual(f["entity_id"], "m_brick")
        self.assertEqual(f["material"], "brick")
        why = " ".join(f["why"])
        self.assertIn("r_minus_g", why)
        self.assertIn("chroma", why)

    def test_no_false_positive_on_terrazzo(self):
        """terrazzo 色度只有 2（跟灰面一样），靠方差判据不能误杀。"""
        r = verify_visuals(self.scene, FIXED)
        terra = next(x for x in r["results"] if x["material"] == "terrazzo")
        self.assertTrue(terra["ok"])
        self.assertLess(terra["chroma"], 5.0, "terrazzo 本就低色度")
        self.assertGreater(terra["variance"], 120.0, "靠高方差通过")

    def test_mcp_tool_registered(self):
        tool = next(t for t in mcp_server.TOOLS if t["name"] == "verify_visuals")
        self.assertEqual(tool["parameters"]["required"], ["png"])
        r = mcp_server.handle_tool("verify_visuals", {"png": str(BROKEN), "scene": self.scene})
        self.assertFalse(r["ok"])
        self.assertEqual(r["failures"][0]["entity_id"], "m_brick")

    def test_missing_png_guidance(self):
        r = verify_visuals(self.scene, "/nope.png")
        self.assertFalse(r["ok"])
        self.assertIn("next", r)


if __name__ == "__main__":
    unittest.main()


class TestFieldInfoTool(unittest.TestCase):
    """AI 验收反馈：文档引用 field_info 8 次但 MCP 没有这个工具（幽灵工具）。"""

    def test_field_info_tool_exists(self):
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertIn("field_info", names, "文档 8 处引用 field_info，工具必须存在")

    def test_field_info_returns_material_choices(self):
        r = mcp_server.handle_tool("field_info", {"key": "entity.material"})
        self.assertTrue(r["ok"])
        self.assertIn("marble", r["allowed"])
        self.assertIn("terrazzo", r["allowed"])

    def test_field_info_unknown_gives_suggestion(self):
        r = mcp_server.handle_tool("field_info", {"key": "entity.materail"})
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("suggest") or r.get("next"))
