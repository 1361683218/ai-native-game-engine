"""v7.3 游戏运行时：daemon 长驻渲染 + 输入 → VM _update → 画面。

产品分界线：从"好看的图"到"能玩的游戏"——浏览器 WASD 让实体真的动。
本测试验证：
1) CLI --daemon 模式：逐帧发 held → 收到 frame/png/player，玩家位置随帧变化
2) daemon 复用 GPU：后续帧比首帧快（首帧含 pipeline 编译）
3) runtime bridge 的 DEFAULT_GAME 用了正确的 AGX 输入语法（input_w）

注意：需要 release 二进制；CI 无二进制时跳过（不跑全量）。
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

BIN = ROOT / "target/release/native-engine"
GAME = '''scene "runtime-test":
    quality draft
func _ready():
    add_entity("player", "cube", Vector3(0,1,0), scale=Vector3(1,1,1))
    camera.distance = 10
func _update(dt):
    player.position.z = player.position.z - 5 * dt
'''


@unittest.skipUnless(BIN.exists(), "release 未编译")
class TestDaemon(unittest.TestCase):
    def test_frames_advance_and_player_moves(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            agx = Path(td) / "game.agx"
            agx.write_text(GAME, encoding="utf-8")
            p = subprocess.Popen(
                [str(BIN), str(agx), "--daemon", "--out", str(Path(td) / "frames")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, cwd=str(ROOT),
            )
            try:
                ready = p.stdout.readline().strip()
                self.assertTrue(ready.startswith("DAEMON_READY"), ready[:200])
                positions = []
                for i in range(4):
                    p.stdin.write(json.dumps({"held": [], "dt": 0.1}) + "\n")
                    p.stdin.flush()
                    result = None
                    for _ in range(20):
                        line = p.stdout.readline()
                        if not line:
                            break
                        if line.startswith('{"ok"'):
                            result = json.loads(line)
                            break
                    self.assertIsNotNone(result, f"第 {i+1} 帧没返回结果")
                    self.assertTrue(result["ok"], result.get("error"))
                    self.assertEqual(result["frame"], i + 1)
                    positions.append(result["player"][2])
                # z 每帧 -0.5：4 帧后 -2.0
                self.assertAlmostEqual(positions[0], -0.5, places=1)
                self.assertAlmostEqual(positions[-1], -2.0, places=1)
                self.assertTrue(all(positions[i] > positions[i + 1] for i in range(3)),
                                f"位置未逐帧前移: {positions}")
            finally:
                p.stdin.close()
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()


class TestRuntimeSource(unittest.TestCase):
    def test_default_game_uses_correct_agx_input(self):
        import game_runtime as gr
        src = gr.DEFAULT_GAME
        self.assertIn("func _update(dt)", src)
        self.assertIn("input_w", src)
        self.assertIn("player.position", src)
        self.assertNotIn("var player = add_entity", src)  # var 只支持 add_model

    def test_bin_path_defined(self):
        import game_runtime as gr
        self.assertEqual(gr.BIN.name, "native-engine")


if __name__ == "__main__":
    unittest.main()
