"""可玩游戏回归测试：collector.agx 的玩法逻辑必须真的能玩。

验证 AI 写的 .agx 游戏：
- WASD 输入驱动玩家移动
- 碰到宝石得分（persist 跨帧状态）
- 宝石被收集后瞬移（不能原地刷分）
- 分数有可视化反馈（相机高度）
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target" / "release" / "agxc"
GAME = ROOT / "games" / "collector.agx"


@unittest.skipUnless(AGXC.exists() and GAME.exists(), "需要编译 agxc 和游戏文件")
class TestCollectorGame(unittest.TestCase):
    def vm(self, frames: int, inputs: str = ""):
        cmd = [str(AGXC), "--vm", str(GAME), "--frames", str(frames), "--dt", "0.1"]
        if inputs:
            cmd += ["--input", inputs]
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout[-500:] + r.stderr[-500:])
        return json.loads(r.stdout)

    def test_game_compiles(self):
        r = subprocess.run([str(AGXC), str(GAME)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout[-400:])
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"], d)
        self.assertEqual(len(d["scene"]["entities"]), 5, "地面+玩家+3宝石")

    def test_wasd_moves_player(self):
        base = self.vm(5)
        px0 = base["scene"]["entities"][1]["position"][0]
        right = self.vm(5, "d")
        px1 = right["scene"]["entities"][1]["position"][0]
        self.assertGreater(px1, px0 + 2.0, f"按 D 应右移: {px0} → {px1}")
        left = self.vm(5, "a")
        px2 = left["scene"]["entities"][1]["position"][0]
        self.assertLess(px2, px0 - 2.0, f"按 A 应左移: {px0} → {px2}")

    def test_collect_scores_and_relocates(self):
        # 起点 (0,0)，按 D 10 帧到 x=7，途中碰到 gem1(x=4) → 得分
        r = self.vm(10, "d")
        score = r["trace"][-1]["vars"]["score"]
        self.assertGreaterEqual(score, 1, f"碰到宝石应得分: {r}")
        # 宝石被收集后必须瞬移（不能留在 x=4 原地刷分）
        gem1_x = r["scene"]["entities"][2]["position"][0]
        self.assertNotAlmostEqual(gem1_x, 4.0, places=1,
                                  msg=f"gem1 应瞬移离开 x=4，实际 {gem1_x}")
        # 分数可视化：相机高度随分数上升
        self.assertGreater(r["scene"]["camera"]["height"], 18.0,
                           f"得分后相机应升高: {r['scene']['camera']['height']}")

    def test_score_persists_across_frames(self):
        r = self.vm(10, "d")
        scores = [int(t["vars"]["score"]) for t in r["trace"]]
        # 分数单调不减（persist 不会每帧重置）
        self.assertEqual(scores, sorted(scores), f"分数应单调不减: {scores}")
        self.assertGreater(scores[-1], scores[0])


if __name__ == "__main__":
    unittest.main()
