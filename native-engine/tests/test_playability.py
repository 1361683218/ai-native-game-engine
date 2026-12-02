"""MVP-1：可玩性 fitness 接入 AI 闭环。

范式转换的地基：AI 写完游戏第一次能收到客观、可复现、可证伪的分数，
而不是自己看图自评。测试钉住：
1) 按帧采样签名（终局相同但轨迹不同 → 不同指纹）
2) 反刷分守卫（score=score+dt 被识破）
3) learning curve 确定性 + 区分度（无精通 vs 有梯度）
4) MCP 工具暴露 + game_maker 接入
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import playability as p  # noqa: E402
import mcp_server as m  # noqa: E402

CHEAT = '''scene "cheat":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist score=0
    score=score+dt
'''

SKILL = '''scene "skill":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
    add_entity("gem","sphere",Vector3(3,1,0))
func _update(dt):
    persist score=0
    if input_d==1:
        p.position.x=p.position.x+5*dt
    if overlap("p","gem")==1:
        audio_play("coin")
        score=score+1
        gem.position.x=gem.position.x+6
'''

STEP_BASE = '''scene "steps":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist counter=0
'''


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestFitness(unittest.TestCase):
    def test_anti_cheat_catches_score_per_frame(self):
        r = p.evaluate(source=CHEAT, frames=60)
        self.assertTrue(r.get("ok"), str(r)[:200])
        self.assertTrue(r.get("anti_cheat", {}).get("suspected"),
                        "score=score+dt 应被识破")
        self.assertLessEqual(r.get("fitness", 100), 30, "刷分游戏应压到低分")
        self.assertTrue(any("刷分" in h for h in r.get("hints", [])))

    def test_real_game_not_flagged(self):
        r = p.evaluate(source=SKILL, frames=60)
        self.assertTrue(r.get("ok"))
        self.assertFalse(r.get("anti_cheat", {}).get("suspected"))
        self.assertGreater(r.get("fitness", 0), 30)

    def test_signature_is_trajectory_not_final(self):
        # 两个游戏终局 counter 相同，但一个逐帧涨一个一次性涨
        gradual = STEP_BASE + "    counter=counter+1\n"
        jump = STEP_BASE + "    if frame==20:\n        counter=20\n"
        a = p._run(gradual, 30, "")
        b = p._run(jump, 30, "")
        self.assertTrue(a.get("ok") and b.get("ok"))
        sa, sb = p._signature(a), p._signature(b)
        self.assertNotEqual(sa, sb, "轨迹不同 → 指纹必须不同（终局值可能相同）")

    def test_learning_gain_deterministic(self):
        a = p.learning_curve(SKILL, episodes=8, frames=40, seed=7)
        b = p.learning_curve(SKILL, episodes=8, frames=40, seed=7)
        self.assertEqual(a["scores"], b["scores"], "同 seed 必须可复现")

    def test_learning_gain_distinguishes_mastery(self):
        flat = p.learning_curve(CHEAT, episodes=8, frames=40, seed=7)
        skilled = p.learning_curve(SKILL, episodes=8, frames=40, seed=7)
        # 刷分游戏每局分数一样 → gain=0
        self.assertAlmostEqual(flat["gain"], 0.0, places=1)
        self.assertTrue(skilled["gain"] > 0 or skilled["slope"] > 0,
                        "有目标的游戏应有学习信号")


class TestIntegration(unittest.TestCase):
    def test_mcp_tools_exposed(self):
        names = {t["name"] for t in m.TOOLS}
        self.assertIn("playability_check", names)
        self.assertIn("learning_curve", names)

    def test_mcp_playability_works(self):
        r = m.handle_tool("playability_check", {"source": CHEAT, "frames": 40})
        self.assertTrue(r.get("ok"))
        self.assertIn("fitness", r)
        self.assertIn("anti_cheat", r)

    def test_game_maker_has_fitness_hook(self):
        s = (ROOT / "tools/game_maker.py").read_text(encoding="utf-8")
        self.assertIn("def fitness_of", s)
        self.assertIn("fitness = fitness_of(src)", s)
        self.assertIn("previous_fitness", s)

    def test_frontend_shows_fitness(self):
        s = (ROOT / "tools/game_maker.html").read_text(encoding="utf-8")
        self.assertIn("showFitness", s)
        self.assertIn("fitnessBox", s)


if __name__ == "__main__":
    unittest.main()
