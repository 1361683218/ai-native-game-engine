"""v6.2 动画混合树闭环：AI 只凭能力查询写出的 AGX 必须把动画字段带进场景。

fixture 来自一次真实 AI 验收：子代理查 agx_capabilities + 读 codegen 源码，
用 add_model(..., animation="Walk", animation_blend_to="Run", animation_blend=0.5)
写出场景。当时暴露三个真 bug（本测试全部钉住）：
1) scene_model.py note 字符串没转义 → 模块 import 失败，mcp_server 全挂
2) add_entity kwargs 的 animation 走数字解析 → E_TYPE
3) add_model 静默丢弃动画 kwargs → AI 以为生效其实没有（最危险）

轻量：纯 Python 编译，不启动引擎。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

AI_ANSWER = '''scene "ai-blend":
    quality draft
func _ready():
    var fox = add_model("fox", "assets/models/Fox/Fox.gltf", scale=0.018, animation="Walk", animation_blend_to="Run", animation_blend=0.5)
    camera.distance = 7.0
'''


class TestAnimationBlend(unittest.TestCase):
    def test_scene_model_imports(self):
        """AI 反馈的硬伤：note 字符串里的 "Walk" 没转义导致整个模块崩。"""
        import scene_model as sm   # noqa: F811
        info = sm.field_info("entity.animation_blend")
        self.assertTrue(info["ok"])
        self.assertEqual(info["type"], "float")
        self.assertIn("Run", sm.field_info("entity.animation_blend_to")["note"])

    def test_mcp_imports_with_scene_model(self):
        import mcp_server as m
        self.assertIn("field_info", [t["name"] for t in m.TOOLS])

    def test_add_model_keeps_animation_fields(self):
        """核心：AI 的自然写法必须把三个字段带进场景 JSON。"""
        import agx
        r = agx.compile_source(AI_ANSWER)
        self.assertTrue(r.get("ok"), str(r)[:300])
        fox = next(e for e in r["scene"]["entities"] if e["id"] == "fox")
        self.assertEqual(fox["model"], "assets/models/Fox/Fox.gltf")
        self.assertEqual(fox["animation"], "Walk")
        self.assertEqual(fox["animation_blend_to"], "Run")
        self.assertEqual(fox["animation_blend"], 0.5)

    def test_add_entity_accepts_string_animation(self):
        import agx
        src = '''scene "blend":
    quality draft

func _ready():
    add_entity("fox", "cube", Vector3(0,0,0), animation="Walk", animation_blend_to="Run", animation_blend=0.3)
'''
        r = agx.compile_source(src)
        self.assertTrue(r.get("ok"), str(r)[:300])
        fox = r["scene"]["entities"][0]
        self.assertEqual(fox["animation"], "Walk")
        self.assertEqual(fox["animation_blend"], 0.3)

    def test_unknown_add_model_kwarg_rejected(self):
        """静默丢弃是最危险的——至少要明确报错。"""
        import agx
        src = AI_ANSWER.replace('animation="Walk"', 'animatoin="Walk"')
        r = agx.compile_source(src)
        self.assertFalse(r.get("ok"))
        self.assertIn("animatoin", str(r))


if __name__ == "__main__":
    unittest.main()
