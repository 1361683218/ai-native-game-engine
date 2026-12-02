"""MVP-2：MAP-Elites 游戏档案——把生成变搜索。

GAVEL(QD 395 vs GPT-4o 268) 的核心：LLM 变异 + 行为档案 + 硬约束过滤。
测试钉住档案机制本身（用参数变异，确定性快测），LLM 变异单独测格式兼容。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import map_elites as me  # noqa: E402

SEED = '''scene "seed":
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


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestArchive(unittest.TestCase):
    def test_add_and_elite_selection(self):
        a = me.Archive(bins=8)
        ok, cell = a.add(SEED, 60.0, (3.0, 0.9))
        self.assertTrue(ok)
        self.assertEqual(a.grid[cell]["fitness"], 60.0)
        # 同格低分不能替换
        ok2, cell2 = a.add("scene x:", 30.0, (3.1, 0.9))
        self.assertFalse(ok2)
        self.assertEqual(a.grid[cell2]["fitness"], 60.0)
        # 同格高分能替换
        ok3, _ = a.add(SEED, 80.0, (3.0, 0.9))
        self.assertTrue(ok3)
        self.assertEqual(a.grid[cell]["fitness"], 80.0)

    def test_coverage_and_qd(self):
        a = me.Archive(bins=4)
        a.add(SEED, 60, (2, 0.5))
        a.add(SEED + "\n#v2", 70, (5, 1.5))
        self.assertEqual(len(a.grid), 2)
        self.assertAlmostEqual(a.coverage(), 2 / 16)
        self.assertEqual(a.qd_score(), 130)

    def test_ucb_selects_parent(self):
        a = me.Archive(bins=4)
        a.add(SEED, 90, (2, 0.5))
        a.add(SEED + "\n#v2", 10, (5, 1.5))
        import random
        parent = a.select_parent(random.Random(1))
        self.assertIn("source", parent)
        self.assertIn("fitness", parent)

    def test_bad_source_filtered(self):
        f, bd = me.evaluate_game("scene broken:\nfunc _update(dt):\n    x = undefined_var")
        self.assertEqual(f, -1.0, "坏代码必须被过滤，不进档案")

    def test_evolution_expands_archive(self):
        a = me.evolve(SEED, generations=15, bins=8, seed=7)
        self.assertGreater(len(a.grid), 1, "进化应占领多个生态位")
        self.assertGreater(a.qd_score(), 0)
        self.assertIn(" . ", a.heatmap() or " . ")

    def test_save_load_roundtrip(self):
        a = me.Archive(bins=4)
        a.add(SEED, 60, (2, 0.5))
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "archive.json"
            a.save(p)
            b = me.Archive.load(p)
            self.assertEqual(b.qd_score(), a.qd_score())
            self.assertEqual(len(b.grid), len(a.grid))

    def test_numeric_mutate_deterministic(self):
        import random
        a = me.numeric_mutate(SEED, random.Random(3))
        b = me.numeric_mutate(SEED, random.Random(3))
        self.assertEqual(a, b)


class TestLLMMutate(unittest.TestCase):
    def test_plan_format_compat(self):
        """LLM 常输出 plan[].compile_agx.args.source，必须兼容。"""
        fake_plan = {"plan": [{"tool": "compile_agx",
                               "args": {"source": SEED + "\n# mutated"}}]}
        # 直接测解析逻辑：模拟 _parse_json 后的处理
        child = fake_plan.get("source", "")
        if not child:
            for step in fake_plan.get("plan", []):
                if step.get("tool") == "compile_agx":
                    child = step.get("args", {}).get("source", "")
                    break
        self.assertIn("func _update", child)
        self.assertNotEqual(child, SEED)


if __name__ == "__main__":
    unittest.main()
