"""运行时 VM → renderer 端到端闭环测试。

验证 `func _update(dt)` 的结果真的能改变 GPU 渲染输出：
同一个 .agx、同一个 time，跑 N 帧 VM vs 不跑，PNG 必须不同。
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "release" / "native-engine"

AGX = '''scene "vm-render-test":
    subject eiffel-tower
    mood day
    quality draft
func _ready():
    var tower = add_model("tower", "eiffel-tower", 33)
    camera.distance = 12
    fog.density = 0.001
func _update(dt):
    fog.density = fog.density + dt * 0.005
    camera.distance = camera.distance + dt * 2
'''


@unittest.skipUnless(BIN.exists(), "未编译 release 二进制")
class TestVmRender(unittest.TestCase):
    def render(self, agx_path: Path, out: Path, frames: int | None = None):
        cmd = [str(BIN), str(out), str(agx_path), "1.5"]
        if frames is not None:
            cmd += ["--frames", str(frames)]
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-600:] + r.stderr[-600:])
        stats = {}
        for line in r.stdout.splitlines():
            if line.startswith("STATS_JSON:"):
                stats = json.loads(line.split("STATS_JSON:", 1)[1])
        return out.read_bytes(), stats, r.stdout

    def test_vm_changes_render_output(self):
        with tempfile.TemporaryDirectory() as td:
            agx = Path(td) / "scene.agx"
            agx.write_text(AGX, encoding="utf-8")
            off, stats_off, log_off = self.render(agx, Path(td) / "off.png")
            on, stats_on, log_on = self.render(agx, Path(td) / "on.png", frames=6)
            self.assertNotEqual(off, on, "VM 跑过之后图像必须不同")
            self.assertIn("VM: 6 帧", log_on)
            self.assertNotIn("VM:", log_off)
            # 雾变浓 → 色彩层次减少
            self.assertLess(stats_on.get("color_bins", 99), stats_off.get("color_bins", 0),
                            f"雾浓度增加应降低 color_bins: {stats_off} vs {stats_on}")

    def test_vm_scene_entity_stays_consistent(self):
        """VM 只改值不改结构：实体数量必须保持不变（GPU mesh 不能失配）"""
        with tempfile.TemporaryDirectory() as td:
            agx = Path(td) / "scene.agx"
            agx.write_text(AGX, encoding="utf-8")
            _, _, log_off = self.render(agx, Path(td) / "off.png")
            _, _, log_on = self.render(agx, Path(td) / "on.png", frames=3)
            self.assertIn("(1 个实体)", log_off)
            self.assertIn("(1 个实体)", log_on)


if __name__ == "__main__":
    unittest.main()
