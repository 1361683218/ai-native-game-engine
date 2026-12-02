"""v7.5 物理：重力 + AABB 碰撞，作为 AGX VM 内置纯函数。

设计：不改 eval_call 签名（scene 只读），物理查询做成纯函数：
- fall_y(y,vy,dt,floor) → 积分并落地夹紧后的 y
- landed(y,floor) → 是否着地（AI 用它清零 persist vy）
- overlap(a,b) → 两实体 AABB 是否重叠（0/1，"吃方块"判定）
- dist(a,b) → 两实体中心距离

AI 维护 persist vy；物理函数只算不存——符合封闭语法纯函数风格。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server as m  # noqa: E402

# 玩家从高处落下，落地后碰到金币 → 计分
FALL_AND_COLLIDE = '''scene "physics-test":
    quality draft

func _ready():
    add_entity("player", "cube", Vector3(0,5,0), scale=Vector3(1,1,1))
    add_entity("coin", "cube", Vector3(0,1,0), scale=Vector3(1,1,1), emissive=1)
    camera.distance = 12

func _update(dt):
    persist vy = 0
    persist score = 0
    vy = vy - 9.8 * dt
    player.position.y = fall_y(player.position.y, vy, dt, 1)
    if landed(player.position.y, 1):
        vy = 0
    if overlap("player", "coin") == 1:
        score = score + 1
        coin.position.z = coin.position.z - 20
'''

DIST_TEST = '''scene "dist-test":
    quality draft

func _ready():
    add_entity("a", "cube", Vector3(0,0,0))
    add_entity("b", "cube", Vector3(3,4,0))

func _update(dt):
    persist d = 0
    d = dist("a", "b")
'''


def vm(source: str, frames: int, dt: float = 0.033) -> dict:
    return m.handle_tool("run_agx_vm", {"source": source, "frames": frames, "dt": dt})


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestPhysics(unittest.TestCase):
    def test_gravity_lands_on_floor(self):
        r = vm(FALL_AND_COLLIDE, 40)
        self.assertTrue(r.get("ok"), str(r)[:300])
        p = next(e for e in r["scene"]["entities"] if e["id"] == "player")
        self.assertAlmostEqual(p["position"][1], 1.0, places=2,
                               msg="40 帧后玩家应落到地面 y=1")

    def test_collision_triggers_score(self):
        r = vm(FALL_AND_COLLIDE, 40)
        score = [v for k, v in r["trace"][-1].get("vars", {}).items() if "score" in k]
        self.assertEqual(score, [1.0], "玩家落到金币上应触发 overlap → score=1")

    def test_dist_returns_euclidean(self):
        r = vm(DIST_TEST, 2)
        self.assertTrue(r.get("ok"), str(r)[:200])
        d = [v for k, v in r["trace"][-1].get("vars", {}).items() if k == "d"]
        self.assertAlmostEqual(d[0], 5.0, places=2)  # sqrt(3²+4²)=5

    def test_overlap_unknown_entity_guidance(self):
        bad = FALL_AND_COLLIDE.replace('overlap("player", "coin")', 'overlap("player", "ghost")')
        r = vm(bad, 2)
        self.assertFalse(r.get("ok"))
        self.assertIn("ghost", str(r))
        self.assertIn("scene_state", r.get("next", ""))


if __name__ == "__main__":
    unittest.main()
