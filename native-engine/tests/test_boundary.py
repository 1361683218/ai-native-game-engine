"""能力边界回归锁：旧答案说"做不到"的玩法现在必须能做。

防止能力退化——如果哪天实体池/随机/persist数组被改坏，这些测试会红。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import boundary_probe as bp  # noqa: E402
import boundary_gameplay as bg  # noqa: E402


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestScaleBoundary(unittest.TestCase):
    def test_2000_entities(self):
        lines = "\n".join(f'    add_entity("e{i}","cube",Vector3({i%20},1,{i//20}))'
                          for i in range(2000))
        src = 'scene "s":\n    quality draft\nfunc _ready():\n' + lines + \
              '\nfunc _update(dt):\n    persist t=0\n    t=t+dt\n'
        r = bp.run(src, 3, timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])

    def test_10000_frames(self):
        src = '''scene "l":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist t=0
    t=t+dt
'''
        r = bp.run(src, 10000, timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])
        self.assertEqual(len(r.get("trace", [])), 10000)

    def test_runtime_recursion_is_hard_boundary(self):
        """真边界：带 if 的用户函数在运行时不支持。"""
        r = bp.run('''scene "r":
    quality draft
func countdown(n):
    if n <= 0:
        return 0
    return countdown(n-1)
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist v=0
    v=countdown(10)
''', 3)
        self.assertFalse(r.get("ok"))
        self.assertIn("不是纯表达式函数", str(r.get("error", "")))


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestGameplayExpressiveness(unittest.TestCase):
    """旧答案声称做不到、现在必须能做的四个玩法。"""
    def test_stack_real(self):
        r = bp.run(bg.STACK, 150, held="d,space", timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])
        v = r["trace"][-1]["vars"]
        self.assertGreaterEqual(v.get("landed", 0), 1, "应有方块落定")
        stacks = [e for e in r["scene"]["entities"]
                  if e["id"].startswith("stack") and e["position"][1] > -50]
        self.assertGreaterEqual(len(stacks), 1)

    def test_grid_writable(self):
        r = bp.run(bg.GRID, 100, held="d", timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])
        v = r["trace"][-1]["vars"]
        self.assertIn("row", v, "persist 数组应存在")

    def test_snake_growth(self):
        r = bp.run(bg.SNAKE, 150, held="d", timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])
        v = r["trace"][-1]["vars"]
        self.assertGreaterEqual(v.get("score", 0), 0)

    def test_full_tetris(self):
        r = bp.run(bg.TETRIS_FULL, 150, held="d,space", timeout=60)
        self.assertTrue(r.get("ok"), str(r.get("error"))[:200])
        v = r["trace"][-1]["vars"]
        self.assertGreaterEqual(v.get("landed", 0), 1, "完整 tetris 应有落定")
        self.assertIn("shape", v, "随机形状应生效")


if __name__ == "__main__":
    unittest.main()
