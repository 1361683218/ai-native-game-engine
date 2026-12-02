"""端到端验收的诚实发现——防止 fitness 被假象欺骗。

真 LLM 跑 6 代后 fitness 79.5→96.8 看似成功，但深挖发现：
1) gen3 的 10 秒计时器在 90 帧(3秒)窗口内从不触发 → 死代码骗过短评估
2) 350 帧时那段代码触发 '__kw' 运行时错误 → 末代其实跑不起来
3) learning_gain 全程为负：bot 记忆被非平稳环境(gem 瞬移)干扰
4) verdict 停在 too_hard：弱 bot 拿不到分

本测试钉住修复：长周期体检必须抓住"短评估看不见"的崩溃。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import playability as p  # noqa: E402

TRIAL = ROOT / "projects/.evolution/trial.json"

# 复现那个致命死代码：_update 里 add_entity + 10 秒计时
DEAD_CODE = '''scene "dead":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist timer = 0
    timer = timer + dt
    if timer >= 10:
        add_entity("gameover","cube",Vector3(0,4,0), color=Vector3(1,0,0), emissive=1)
'''


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestLongRunCheck(unittest.TestCase):
    def test_short_window_misses_dead_code(self):
        """90 帧内计时器没到 10 秒 → 短评估看起来正常（这正是陷阱）。"""
        r = p._run(DEAD_CODE, 90, "d")
        self.assertTrue(r.get("ok"), "短窗口应看起来正常（否则不算陷阱）")

    def test_long_run_catches_crash(self):
        """长跑触发隐藏分支 → 必须抓到崩溃。"""
        check = p.long_run_check(DEAD_CODE, frames=350)
        self.assertFalse(check["ok"], "长跑崩溃必须被抓到")
        self.assertTrue(check["failures"])
        self.assertIn("长跑崩溃", check["hint"])

    @unittest.skipUnless(TRIAL.exists(), "没有端到端验收记录")
    def test_real_trial_final_is_exposed(self):
        """验收记录里的末代游戏实际长跑崩溃——这是真发现的回归锁。"""
        d = json.loads(TRIAL.read_text(encoding="utf-8"))
        check = p.long_run_check(d["final_source"], frames=350)
        self.assertFalse(check["ok"],
                         "历史末代有 _update 里 add_entity，长跑必须判失败——"
                         "如果这里变成 True，说明代码被修好了，请更新此测试")

    def test_short_evaluation_can_be_fooled(self):
        """短评估给死代码高分——证明为什么必须有长跑守卫。"""
        r = p.evaluate(source=DEAD_CODE, frames=90)
        # 短帧下 idle 分数为 0，反刷分不报警——说明短评估会放过它
        self.assertFalse(r.get("anti_cheat", {}).get("suspected", False))


class TestHonestyWiring(unittest.TestCase):
    def test_game_maker_checks_long_run(self):
        s = (ROOT / "tools/game_maker.py").read_text(encoding="utf-8")
        self.assertIn("long_run_check", s)
        self.assertIn("long_run_ok", s)

    def test_trial_checks_long_run(self):
        s = (ROOT / "tools/evolution_trial.py").read_text(encoding="utf-8")
        self.assertIn("long_run_check", s)
        self.assertIn("m[\"long_run_ok\"]", s)
        self.assertIn("fitness 提升是假象", s)

    def test_mcp_exposes_long_run(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from mcp_server import TOOLS
        names = {t["name"] for t in TOOLS}
        self.assertIn("long_run_check", names)


if __name__ == "__main__":
    unittest.main()
