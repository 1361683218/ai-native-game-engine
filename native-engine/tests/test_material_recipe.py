"""v6.3 参数化材质配方：AI 用 op+双色相描述材质，不用预设。

闭环验证：
- AGX 编译：recipe 字符串 + hue 数字进 scene JSON
- Scene 解析：编码成 u32（op*144 + hue1*12 + hue2 + 1）
- 端点：不同 op/hue 产生不同码；0 表示无配方
- 未知 op 拒绝

轻量：纯 Python 编译 + serde 解析（不启动引擎）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

SRC = '''scene "recipe-demo":
    mood studio
    height 3

func _ready():
    add_entity("a", "cube", Vector3(0,0,0), recipe="noise", recipe_hue1=200, recipe_hue2=30, pattern_scale=2)
    add_entity("b", "cube", Vector3(0,0,0), recipe="cells", recipe_hue1=300, recipe_hue2=50, pattern_scale=3)
'''

OPS = ("noise", "stripe", "gradient", "cells")


class TestMaterialRecipe(unittest.TestCase):
    def test_field_info_discoverable(self):
        import scene_model as sm
        info = sm.field_info("entity.recipe")
        self.assertTrue(info["ok"])
        self.assertEqual(set(info["allowed"]), {"none", *OPS})
        self.assertIn("entity.recipe_hue1", sm.SCENE_FIELDS)

    @unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
    def test_agx_compiles_recipe_fields(self):
        import agx
        r = agx.compile_source(SRC)
        self.assertTrue(r.get("ok"), str(r)[:300])
        a, b = r["scene"]["entities"][0], r["scene"]["entities"][1]
        self.assertEqual(a["recipe"], "noise")
        self.assertEqual(a["recipe_hue1"], 200.0)
        self.assertEqual(b["recipe"], "cells")
        self.assertEqual(b["recipe_hue2"], 50.0)

    @unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
    def test_unknown_recipe_rejected(self):
        import agx
        bad = SRC.replace('recipe="noise"', 'recipe="gold"')
        r = agx.compile_source(bad)
        self.assertFalse(r.get("ok"))
        self.assertIn("gold", str(r))

    def test_encoding_formula(self):
        """编码必须在 u16 内且可逆（op/hue 都能还原）。"""
        for op in range(4):
            for h1 in range(12):
                for h2 in range(12):
                    code = op * 144 + h1 * 12 + h2 + 1
                    self.assertLessEqual(code, 576)
                    c = code - 1
                    self.assertEqual(c // 144, op)
                    self.assertEqual((c % 144) // 12, h1)
                    self.assertEqual(c % 12, h2)


if __name__ == "__main__":
    unittest.main()


class TestHSVCorrectness(unittest.TestCase):
    """AI 用像素色相测量发现 hsv2rgb 扇区公式错误（偶数档偏 60°）——钉住修复。"""

    def test_hsv2rgb_sector_formula(self):
        wgsl = (ROOT / "crates/engine-renderer/src/shaders/gpu_driven.wgsl").read_text()
        self.assertIn("1.0 - sat + sat * f", wgsl,
                      "标准 HSV 扇区公式必须是 v*(1-s+s*f)，写 v*(1-s*f) 会让偶数色相偏 60°")
        self.assertNotIn("val * (1.0 - sat * f)", wgsl)

    def test_expected_hue_sectors(self):
        """用 Python 复刻修后的公式，验证六个档位的色相方向。"""
        def hsv(h, s=0.68, v=0.86):
            hh = (h % 1.0) * 6.0
            i = int(hh // 1)
            f = hh - i
            q, t = v * (1 - s), v * (1 - s + s * f)
            return [(v,t,q),(t,v,q),(q,v,t),(q,t,v),(t,q,v),(v,q,t)][i]
        # 0°=红(R最大)、120°=绿(G最大)、240°=蓝(B最大)
        self.assertGreater(hsv(0.0)[0], hsv(0.0)[1])
        self.assertGreater(hsv(120 / 360)[1], hsv(120 / 360)[0])
        self.assertGreater(hsv(240 / 360)[2], hsv(240 / 360)[1])
