"""v7.8 玩法原语：确定性随机 + 批量实体 + 状态机教学。

用户"先补引擎层"——差距分析发现 AI 手搓随机(无random)、手搓批量(tetris 25处)、
timer/emit 有能力但 prompt 没教。本测试钉住：
1) 随机同种子可复现（AI 自检/评分的前提）
2) rand_range/rand_int 边界正确
3) 批量 move/hide/count 真改实体
4) studio prompt + agx_capabilities 教了新原语
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server as m  # noqa: E402

AGXC = ROOT / "target/release/agxc"

RANDOM = '''scene "rand-test":
    quality draft
func _ready():
    random_seed(42)
    add_entity("player", "cube", Vector3(0,1,0))
func _update(dt):
    persist roll = 0
    roll = rand_int(1, 6)
'''

RANGE = '''scene "range-test":
    quality draft
func _ready():
    random_seed(7)
    add_entity("player", "cube", Vector3(0,1,0))
func _update(dt):
    persist v = 0
    v = rand_range(10, 20)
'''

BATCH = '''scene "batch-test":
    quality draft
func _ready():
    add_entity("enemy0", "cube", Vector3(0,1,0))
    add_entity("enemy1", "cube", Vector3(2,1,0))
    add_entity("enemy2", "cube", Vector3(4,1,0))
    add_entity("player", "cube", Vector3(0,1,5))
func _update(dt):
    persist alive = 0
    move_all("enemy", 0, 0, -1)
    alive = count_alive("enemy", -50)
    if alive == 3:
        hide_all("enemy0")
        alive = count_alive("enemy", -50)
'''

EVENT = '''signal hit

scene "event-test":
    quality draft
func _ready():
    add_entity("player", "cube", Vector3(0,1,0))
func _update(dt):
    if frame == 1:
        timer("burst", 0.5)
    if timer_done("burst"):
        emit("hit", 10)
'''


def vm(src: str, frames: int = 5) -> dict:
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False) as f:
        f.write(src); path = f.name
    r = subprocess.run([str(AGXC), "--vm", path, "--frames", str(frames), "--dt", "0.033"],
                       capture_output=True, text=True, cwd=str(ROOT), timeout=30)
    return json.loads(r.stdout)


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestRandom(unittest.TestCase):
    def test_deterministic_same_seed(self):
        a = vm(RANDOM)
        b = vm(RANDOM)
        self.assertTrue(a.get("ok"), str(a)[:200])
        rolls_a = [int(f["vars"]["roll"]) for f in a["trace"] if "roll" in f.get("vars", {})]
        rolls_b = [int(f["vars"]["roll"]) for f in b["trace"] if "roll" in f.get("vars", {})]
        self.assertEqual(rolls_a, rolls_b, "同种子必须同序列")
        self.assertTrue(all(1 <= x <= 6 for x in rolls_a), "rand_int 边界 1..6")

    def test_rand_range_bounds(self):
        r = vm(RANGE)
        self.assertTrue(r.get("ok"), str(r)[:200])
        vals = [f["vars"]["v"] for f in r["trace"] if "v" in f.get("vars", {})]
        self.assertTrue(all(10 <= x < 20 for x in vals), f"rand_range 越界: {vals}")


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestBatch(unittest.TestCase):
    def test_move_hide_count(self):
        r = vm(BATCH, frames=3)
        self.assertTrue(r.get("ok"), str(r)[:200])
        alive = [int(f["vars"]["alive"]) for f in r["trace"] if "alive" in f.get("vars", {})]
        self.assertEqual(alive, [2, 2, 2], "3 敌人隐藏 1 个后应剩 2")
        e0 = next(e for e in r["scene"]["entities"] if e["id"] == "enemy0")
        self.assertEqual(e0["position"][1], -100.0, "hide_all 应移到 y=-100")
        e1 = next(e for e in r["scene"]["entities"] if e["id"] == "enemy1")
        self.assertAlmostEqual(e1["position"][2], -3.0, "move_all 每帧 z-1，3帧后 -3")


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestEvents(unittest.TestCase):
    def test_timer_and_emit(self):
        r = vm(EVENT, frames=25)
        self.assertTrue(r.get("ok"), str(r)[:200])
        events = [e for f in r["trace"] for e in f.get("events", []) if e.get("event") == "hit"]
        self.assertTrue(events, "timer 到期后应 emit hit")
        self.assertEqual(events[0]["payload"], 10)


class TestTeaching(unittest.TestCase):
    def test_studio_prompt_teaches_new_primitives(self):
        s = (ROOT / "crates/studio/src/studio_tasks.rs").read_text(encoding="utf-8")
        for token in ("random_seed", "rand_int", "move_all", "count_alive", "timer("):
            self.assertIn(token, s, f"prompt 没教 {token}")

    def test_capabilities_declare_new_primitives(self):
        r = m.handle_tool("agx_capabilities", {})
        s = str(r)
        self.assertIn("rand_int", s)
        self.assertIn("move_all", s)


if __name__ == "__main__":
    unittest.main()
