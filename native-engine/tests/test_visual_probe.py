"""视觉断言闭环：AI 用 visual_probe 机器化验证画面，不靠肉眼猜。

fixture 来自两轮真实 AI 测试：
- v5.6 AI 肉眼发现砖块正面纯灰（全图 STATS_JSON 抓不到）
- v5.7 AI 用本工具断言修复前后，并反馈 3 个真 bug：
  min_chroma 没写进 schema / is_flat 被光照渐变骗过 / dominant 量化太粗。
  这些都已修，本测试钉住修复结果。

轻量：纯 Pillow 读 PNG + 统计，不启动引擎。
"""
import sys
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402
from visual_probe import assert_region, probe_region  # noqa: E402

# 砖块立方体正面区域（AI 自查时机器复核过的位置）
BRICK_FACE = [0.42, 0.48, 0.10, 0.20]
BROKEN = Path("/tmp/ai_material_out.png")   # 修复前：纯灰面
FIXED = Path("/tmp/ai_material_fixed.png")  # 修复后：砖纹面


class TestVisualProbe(unittest.TestCase):
    def test_tool_registered_and_documented(self):
        tool = next(t for t in mcp_server.TOOLS if t["name"] == "visual_probe")
        desc = str(tool)
        # AI 反馈：min_chroma 最关键却没写进 schema——修后必须出现
        self.assertIn("min_chroma", desc)
        self.assertIn("region", tool["parameters"]["properties"])

    @unittest.skipUnless(BROKEN.exists() and FIXED.exists(), "缺 fixture 渲染图")
    def test_chroma_detects_gray_regression(self):
        """修复前色度低→FAIL，修复后色度够→PASS。机器能抓灰面退化。"""
        b = probe_region(BROKEN, BRICK_FACE)
        f = probe_region(FIXED, BRICK_FACE)
        self.assertLess(b["chroma"], 8.0, "修复前应该是灰面（色度<8）")
        self.assertGreater(f["chroma"], 10.0, "修复后应该有砖色（色度>10）")

    @unittest.skipUnless(BROKEN.exists() and FIXED.exists(), "缺 fixture 渲染图")
    def test_flat_not_fooled_by_lighting_gradient(self):
        """AI 反馈：光照渐变让方差74，旧 is_flat 判 False 骗过 not_flat。修复后按色度判。"""
        b = probe_region(BROKEN, BRICK_FACE)
        f = probe_region(FIXED, BRICK_FACE)
        self.assertGreater(b["color_variance"], 25.0, "灰面方差本就高（光照渐变）")
        self.assertTrue(b["is_flat"], "但色度低，必须判为纯色面")
        self.assertFalse(f["is_flat"], "修复后的砖面不应判纯色")

    @unittest.skipUnless(BROKEN.exists() and FIXED.exists(), "缺 fixture 渲染图")
    def test_dominant_quantization_distinguishes(self):
        """AI 反馈：原 4 档量化把红砖和纯灰都归 [96,96,96]。8 档后必须区分。"""
        b = probe_region(BROKEN, BRICK_FACE)
        f = probe_region(FIXED, BRICK_FACE)
        self.assertNotEqual(b["dominant"][0]["rgb"], f["dominant"][0]["rgb"])

    @unittest.skipUnless(BROKEN.exists() and FIXED.exists(), "缺 fixture 渲染图")
    def test_assertion_flips_on_fix(self):
        expect = {"not_flat": True, "min_chroma": 10}
        self.assertFalse(assert_region(BROKEN, BRICK_FACE, expect)["pass"])
        self.assertTrue(assert_region(FIXED, BRICK_FACE, expect)["pass"])

    def test_bad_args_guidance(self):
        r = probe_region("/nope.png", BRICK_FACE)
        self.assertFalse(r["ok"])
        self.assertIn("next", r)
        bad = probe_region("/nope.png", [0.9, 0.9, 0.5, 0.5])  # 路径不存在+越界
        self.assertFalse(bad["ok"])

    def test_mcp_dispatch(self):
        r = mcp_server.handle_tool("visual_probe", {
            "png": str(FIXED) if FIXED.exists() else "/nope.png",
            "region": BRICK_FACE, "expect": {"min_chroma": 10},
        })
        self.assertIn("ok" if not FIXED.exists() else "pass", r)


if __name__ == "__main__":
    unittest.main()


class TestAutoLocate(unittest.TestCase):
    """v5.8：AI 不用猜坐标——从场景几何自动定位实体的屏幕区域。"""

    @unittest.skipUnless(Path("/tmp/ai_material_scene.json").exists(), "缺场景 fixture")
    def test_locate_entity_order_and_region(self):
        from visual_probe import locate_entity
        sc = json.loads(Path("/tmp/ai_material_scene.json").read_text())
        got = {eid: locate_entity(sc, eid)["region"][0] for eid in
               ("m_marble", "m_brick", "m_wood", "m_terrazzo")}
        # 世界 x 从小到大 = 画面从左到右（验证投影约定与 Rust look_at 一致）
        self.assertLess(got["m_marble"], got["m_brick"])
        self.assertLess(got["m_brick"], got["m_wood"])
        self.assertLess(got["m_wood"], got["m_terrazzo"])

    @unittest.skipUnless(Path("/tmp/ai_material_scene.json").exists(), "缺场景 fixture")
    def test_auto_region_detects_regression(self):
        from visual_probe import locate_entity
        sc = json.loads(Path("/tmp/ai_material_scene.json").read_text())
        region = locate_entity(sc, "m_brick")["region"]
        expect = {"not_flat": True, "min_chroma": 10}
        self.assertFalse(assert_region(BROKEN, region, expect)["pass"])
        self.assertTrue(assert_region(FIXED, region, expect)["pass"])

    @unittest.skipUnless(Path("/tmp/ai_material_scene.json").exists(), "缺场景 fixture")
    def test_mcp_auto_locate_no_manual_region(self):
        sc = json.loads(Path("/tmp/ai_material_scene.json").read_text())
        r = mcp_server.handle_tool("visual_probe", {
            "png": str(FIXED) if FIXED.exists() else "/nope.png",
            "entity_id": "m_brick", "scene": sc, "expect": {"min_chroma": 10},
        })
        self.assertEqual(r.get("region_source"), "auto")
        self.assertEqual(r.get("entity_id"), "m_brick")
        self.assertIn("region", r)

    def test_unknown_entity_guidance(self):
        from visual_probe import locate_entity
        r = locate_entity({"entities": []}, "ghost")
        self.assertFalse(r["ok"])
        self.assertIn("next", r)
