"""v7.4 Game Maker：AI 自迭代闭环的自检护栏。

抓到的真 bug（都因"编译过 ≠ 能跑"）：
1) LLM 把 func 缩进在 scene 块内 → compile_agx 成功但 entities 为空 → 空场景
2) LLM 把 camera.height 写在 scene 块 → validate 报 scene 没这个属性
3) AI 改进代码用了未定义变量 patrol_dir → 编译过但 VM step 报错、卡 frame 0

这些都不是"能编译"能发现的——必须跑起来看。本测试用 mock 验证自检逻辑存在。
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import game_maker as gm  # noqa: E402

GOOD = '''scene "test":
    quality draft

func _ready():
    persist score = 0
    add_entity("player", "cube", Vector3(0,1,0))
    camera.distance = 10

func _update(dt):
    if input_w == 1:
        player.position.z = player.position.z - 5 * dt
'''

BAD_INDENT = '''scene "test":
    func _ready():
        add_entity("player", "cube", Vector3(0,1,0))
    func _update(dt):
        player.position.z = 1
'''


class TestPrompt(unittest.TestCase):
    def test_prompt_has_skeleton_and_rules(self):
        p = gm.MAKE_PROMPT
        self.assertIn("func _ready():", p)
        self.assertIn("func _update(dt):", p)
        self.assertIn("顶格无缩进", p)
        self.assertIn("scene 块里只写", p)
        self.assertIn("persist", p)


class TestSemanticSelfCheck(unittest.TestCase):
    """编译过但空场景必须被打回——这是闭环最重要的护栏。"""

    def test_compile_good_has_entities(self):
        import mcp_server as m
        r = m.handle_tool("compile_agx", {"source": GOOD})
        self.assertTrue(r.get("ok"), str(r)[:200])
        self.assertGreater(len(r.get("scene", {}).get("entities", [])), 0)

    def test_bad_indent_compiles_empty(self):
        """复现那个静默 bug：缩进错了，编译仍 ok 但 entities 空。"""
        import mcp_server as m
        r = m.handle_tool("compile_agx", {"source": BAD_INDENT})
        ents = (r.get("scene") or {}).get("entities") or []
        self.assertEqual(len(ents), 0, "这个 bug 若被修复，测试需更新（是好事）")

    def test_make_game_rejects_empty_scene(self):
        """make_game 内含 entities 非空检查——mock LLM 返回缩进错误源码，应重试。"""
        import game_maker as g
        bad_llm = json.dumps({"title": "bad", "reason": "", "preview": "",
                              "source": BAD_INDENT})
        calls = {"n": 0}

        def fake_call_openai(cfg, text, image=None, custom_system=None):
            calls["n"] += 1
            return bad_llm if calls["n"] < 3 else json.dumps(
                {"title": "good", "reason": "", "preview": "", "source": GOOD})

        with patch.object(g.llm, "available", return_value=True), \
             patch.object(g.llm, "config", return_value={"protocol": "openai"}), \
             patch.object(g.llm, "_call_openai", side_effect=fake_call_openai), \
             patch.object(g.gr, "start", return_value={"ok": True, "frame": 1}), \
             patch.object(g.gr, "step", return_value={"ok": True}), \
             patch.object(g.gr, "LAST_ERROR", "", create=True):
            r = g.make_game("test")
        self.assertTrue(r.get("ok"))
        self.assertEqual(r.get("attempts"), 3, "前两次空场景应被打回重试")


if __name__ == "__main__":
    unittest.main()
