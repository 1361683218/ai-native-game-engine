"""MVP-3：对抗 regret + 持久契约（PAIRED / RSIGame 机制）。

钉住：
1) bot 池能区分 cheatable / unsolvable / good_challenge
2) regret 定义正确（强bot最好分 − 弱bot均分）
3) idle_farming 归一化后跨帧数稳定检测
4) 契约持久化为 generator 强制规则，重复命中计数
5) MCP 工具暴露 + game_maker 读契约
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import playability as p  # noqa: E402
import contract  # noqa: E402
import mcp_server as m  # noqa: E402

CHEAT = '''scene "cheat":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist score=0
    score=score+dt
'''

NO_PROGRESS = '''scene "no":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist score=0
'''

GOOD = '''scene "good":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
    add_entity("gem","sphere",Vector3(3,1,0))
func _update(dt):
    persist score=0
    if input_d==1:
        p.position.x=p.position.x+5*dt
    if input_a==1:
        p.position.x=p.position.x-5*dt
    if overlap("p","gem")==1:
        audio_play("coin")
        score=score+1
        gem.position.x=gem.position.x+6
'''


@unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
class TestAdversarial(unittest.TestCase):
    def test_idle_farming_detected_across_frames(self):
        for frames in (30, 60):
            r = p.adversarial_regret(CHEAT, frames=frames)
            self.assertEqual(r["verdict"], "cheatable", f"{frames} 帧应抓到刷分")
            self.assertTrue(any(e["type"] == "idle_farming" for e in r["exploits"]))

    def test_no_progress_detected(self):
        r = p.adversarial_regret(NO_PROGRESS, frames=60)
        self.assertEqual(r["verdict"], "unsolvable")

    def test_good_challenge(self):
        r = p.adversarial_regret(GOOD, frames=90)
        self.assertEqual(r["verdict"], "good_challenge")
        self.assertGreater(r["regret"], 0)
        self.assertGreater(r["protagonist_mean"], 0)

    def test_regret_definition(self):
        r = p.adversarial_regret(GOOD, frames=60)
        self.assertAlmostEqual(r["regret"],
                               r["antagonist_max"] - r["protagonist_mean"], places=1)


class TestContract(unittest.TestCase):
    def test_persist_and_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "contract.json"
            c = contract.Contract.load(path)
            r = p.adversarial_regret(CHEAT, frames=40)
            n = c.add_from_regret(r)
            self.assertGreater(n, 0)
            c.save()
            c2 = contract.Contract.load(path)
            self.assertEqual(len(c2), len(c))
            prompt = c2.as_prompt()
            self.assertIn("历史契约", prompt)
            self.assertIn("禁止重犯", prompt)

    def test_duplicate_increments_hits(self):
        c = contract.Contract()
        self.assertTrue(c.add("x", "规则X"))
        self.assertFalse(c.add("x", "规则X"))
        self.assertEqual(c.rules["x"]["hits"], 2)


class TestIntegration(unittest.TestCase):
    def test_mcp_tools(self):
        names = {t["name"] for t in m.TOOLS}
        self.assertIn("adversarial_check", names)
        self.assertIn("contract_checklist", names)

    @unittest.skipUnless((ROOT / "target/release/agxc").exists(), "agxc 未编译")
    def test_mcp_adversarial(self):
        r = m.handle_tool("adversarial_check", {"source": CHEAT, "frames": 30})
        self.assertTrue(r.get("ok"))
        self.assertEqual(r["verdict"], "cheatable")

    def test_game_maker_reads_contract(self):
        s = (ROOT / "tools/game_maker.py").read_text(encoding="utf-8")
        self.assertIn("contract as _contract", s)
        self.assertIn("contract_text = c.as_prompt()", s)
        self.assertIn("c.add_from_regret", s)

    def test_anthropic_custom_system(self):
        s = (ROOT / "tools/llm.py").read_text(encoding="utf-8")
        self.assertIn("custom_system: str | None = None", s)

if __name__ == "__main__":
    unittest.main()
