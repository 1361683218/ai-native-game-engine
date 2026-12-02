"""v7.1 Game Studio：引导式创作 App 的核心循环。

产品目标：人不懂做游戏，一直点确定就出游戏；AI 提案、人确认、AI 执行。
本测试钉住三件事：
1) 每步提案结构完整（ok/title/ai_says/choices）——前端靠这些渲染"确定"卡片
2) 四步向导能真正执行（load_template/patch_scene/render）
3) 对话意图能映射成可执行提案（规则版；接 LLM 时换实现不换接口）

轻量：纯 Python + mcp_server，不启动 HTTP server、不跑全量。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import game_studio as gs  # noqa: E402
import mcp_server as m  # noqa: E402


class TestProposals(unittest.TestCase):
    def test_all_four_steps_have_valid_proposals(self):
        for kind in ("theme", "mood", "camera", "finish"):
            p = gs.proposal(kind)
            self.assertTrue(p.get("ok"), f"{kind} 提案缺 ok 标记（前端会判失败）")
            self.assertTrue(p.get("title"), f"{kind} 缺 title")
            self.assertTrue(p.get("ai_says"), f"{kind} 缺 AI 理由")
            self.assertTrue(p.get("choices"), f"{kind} 没有可选项")
            self.assertTrue(p.get("tool"), f"{kind} 没有执行工具")

    def test_theme_choices_come_from_real_templates(self):
        p = gs.proposal("theme")
        vals = {c["value"] for c in p["choices"]}
        self.assertIn("shrine", vals)
        self.assertIn("asset-gallery", vals)
        # 每个选择都要有"理由"——这是"点确定有质感"的关键
        for c in p["choices"]:
            self.assertTrue(c.get("reason"), f"{c['value']} 没有理由")

    def test_camera_and_mood_choices(self):
        cam = {c["value"] for c in gs.proposal("camera")["choices"]}
        self.assertIn("arc_reveal", cam)
        mood = {c["value"] for c in gs.proposal("mood")["choices"]}
        self.assertTrue(any(v.startswith("sky:") for v in mood))
        self.assertTrue(any(v.startswith("fog:") for v in mood))


class TestWizardExecution(unittest.TestCase):
    def test_four_steps_execute(self):
        for step, value in (("theme", "shrine"), ("mood", "sky:golden-hour"),
                            ("camera", "arc_reveal"), ("finish", "render")):
            r = gs.apply_choice(step, value)
            self.assertTrue(r.get("ok"), f"{step} 执行失败: {r}")
        st = m.handle_tool("scene_state", {})["scene"]
        self.assertGreater(len(st.get("entities", [])), 0)

    def test_unknown_step_guidance(self):
        r = gs.apply_choice("bogus", "x")
        self.assertFalse(r["ok"])


class TestChatProposals(unittest.TestCase):
    def test_intent_mapping(self):
        cases = [("来点粒子", "patch_scene"), ("画面亮点", "patch_scene"),
                 ("加个运镜", "patch_scene"), ("随便", "render")]
        for text, tool in cases:
            p = gs.chat_propose(text)
            self.assertTrue(p["ok"])
            self.assertEqual(p["tool"], tool)
            self.assertTrue(p.get("preview"), f"'{text}' 没有预览说明")


if __name__ == "__main__":
    unittest.main()


class TestBridgeHardening(unittest.TestCase):
    """AI 验收发现：某工具返回 bool 时 .get 崩——bridge 必须永远返回 dict。"""

    def test_call_always_returns_dict(self):
        import game_studio as gs
        # 正常工具
        r = gs.call("scene_templates", {})
        self.assertIsInstance(r, dict)
        self.assertTrue(r.get("ok"))
        # 未知工具（handle_tool 返回 dict 错误）
        r = gs.call("__nonexistent__", {})
        self.assertIsInstance(r, dict)

    def test_chat_apply_plan(self):
        import game_studio as gs
        gs.call("load_template", {"name": "shrine"})
        r = gs.apply_choice("theme", "shrine")
        self.assertTrue(r.get("ok"))
