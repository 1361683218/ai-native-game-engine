"""P1：HUD 数据层 + AGX 状态机（roadmap_medium_games 第一阶段）。

钉住：
1) 状态机 menu→playing→won 流转 + state_time
2) hud_text/hud_bar 写进 scene JSON，同 id 覆盖
3) 位图字体能渲染 ASCII 到 RGBA
4) studio prompt 教了新能力
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
AGXC = ROOT / "target/release/agxc"

STATE = '''scene "state-test":
    quality draft
func _ready():
    add_entity("p", "cube", Vector3(0,1,0))
func _update(dt):
    persist initialized = 0
    if initialized == 0:
        state_set("menu")
        initialized = 1
    if state_is("menu") == 1:
        if input_space == 1:
            state_set("playing")
    if state_is("playing") == 1:
        if state_time() > 1.0:
            state_set("won")
'''

HUD = '''scene "hud-test":
    quality draft
func _ready():
    add_entity("p", "cube", Vector3(0,1,0))
func _update(dt):
    persist score = 0
    score = score + 1
    hud_text("score", "SCORE " + str(score), 0.02, 0.02)
    hud_bar("hp", 3, 5, 0.02, 0.08)
'''


def run(src: str, frames: int, held: str = "") -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False) as f:
        f.write(src); path = f.name
    cmd = [str(AGXC), "--vm", path, "--frames", str(frames), "--dt", "0.033"]
    if held: cmd += ["--input", held]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=60)
    return json.loads(r.stdout)


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestStateMachine(unittest.TestCase):
    def test_state_transitions(self):
        d = run(STATE, 50, held="space")
        self.assertTrue(d.get("ok"), str(d.get("error"))[:200])
        states = [f["vars"].get("__state") for f in d["trace"]]
        self.assertIn("playing", states)
        self.assertIn("won", states)
        # 顺序：先 menu → playing → won
        first_won = states.index("won")
        self.assertEqual(states[first_won - 1], "playing")

    def test_state_time(self):
        """state_time 在切换后重新开始计时。"""
        src = STATE.replace('''        if state_time() > 1.0:
            state_set("won")''', '''        var t = state_time()''')
        d = run(src, 30, held="space")
        self.assertTrue(d.get("ok"), str(d.get("error"))[:200])
        # 进入 playing 后 state_time 应递增
        times = [f["vars"].get("t") for f in d["trace"] if f["vars"].get("__state") == "playing"]
        self.assertTrue(times)
        self.assertGreater(max(times), min(times))


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestHud(unittest.TestCase):
    def test_hud_written_to_scene(self):
        d = run(HUD, 3)
        self.assertTrue(d.get("ok"), str(d.get("error"))[:200])
        hud = d["scene"].get("hud", [])
        self.assertEqual(len(hud), 2)
        score = next(h for h in hud if h["id"] == "score")
        self.assertEqual(score["text"], "SCORE 3")
        self.assertAlmostEqual(score["x"], 0.02)
        bar = next(h for h in hud if h["id"] == "hp")
        self.assertIn("[", bar["text"])
        self.assertIn("3/5", bar["text"])

    def test_hud_same_id_overwrites(self):
        d = run(HUD, 10)
        hud = d["scene"].get("hud", [])
        self.assertEqual(len(hud), 2, "同 id 多帧写入不应重复堆积")


class TestFont(unittest.TestCase):
    def test_bitmap_font_rgba(self):
        try:
            import engine_hud
        except ImportError:
            self.skipTest("engine-hud 未编译进 Python，用 Rust 单测覆盖")
        w, h, px = engine_hud.render_text("SCORE 42", 2, [255, 255, 255])
        self.assertEqual(h, 14)
        self.assertEqual(len(px), w * h * 4)
        self.assertIn(255, px)

    def test_rust_hud_tests_exist(self):
        s = (ROOT / "crates/engine-hud/src/lib.rs").read_text(encoding="utf-8")
        self.assertIn("pub fn render_text", s)
        self.assertIn("pub fn glyph", s)
        self.assertIn("SCORE 42", s)


class TestTeaching(unittest.TestCase):
    def test_studio_prompt(self):
        s = (ROOT / "crates/studio/src/studio_tasks.rs").read_text(encoding="utf-8")
        for token in ("hud_text", "hud_bar", "state_set", "state_is", "state_time"):
            self.assertIn(token, s)

    def test_capabilities_declare(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import mcp_server as m
        caps = str(m.handle_tool("agx_capabilities", {}))
        self.assertIn("hud_text", caps)
        self.assertIn("state_set", caps)


if __name__ == "__main__":
    unittest.main()


class TestOptionality(unittest.TestCase):
    """用户原则：HUD/状态机是可选模板，不是强制框架。"""

    def test_scene_without_hud_is_empty(self):
        """没有 hud 字段的场景必须解析为空——渲染零开销。"""
        sys.path.insert(0, str(ROOT / "crates/engine-scene/src"))
        # 用编译后的 scene JSON 验证
        r = subprocess.run([str(AGXC), "/tmp/p1_acceptance.agx"] if AGXC.exists() else ["true"],
                           capture_output=True, text=True, cwd=str(ROOT))
        if not AGXC.exists():
            self.skipTest("agxc 未编译")
        scene = json.loads(r.stdout)["scene"]
        self.assertEqual(scene.get("hud", []), [], "编译期 scene 不该有 hud（hud 是运行时产物）")

    def test_prompt_says_optional(self):
        s = (ROOT / "crates/studio/src/studio_tasks.rs").read_text(encoding="utf-8")
        self.assertIn("可选模板", s)
        self.assertIn("不是强制框架", s)
        self.assertIn("自己的小巧思", s)

    def test_renderer_skips_when_no_hud(self):
        s = (ROOT / "crates/engine-renderer/src/lib.rs").read_text(encoding="utf-8")
        self.assertIn('if self.scene.hud.is_empty() { return; }', s)
        self.assertIn('load: wgpu::LoadOp::Load', s)
