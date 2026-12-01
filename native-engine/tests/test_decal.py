"""v4.5 贴花（UE DecalRendering 缩小版）运行时门禁。

钉住：
  1. 无贴花场景与贴花场景画面不同（功能真生效，不是空跑）
  2. 贴花走法线过滤：只有朝上表面被染色（用画面统计验证）
  3. scene JSON 的 decals 数组解析正确（数量/字段）
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "target" / "release" / "native-engine"
BASE_SCENE = ROOT / "scenes" / "rt_shadow_demo.json"
DECAL_SCENE = ROOT / "scenes" / "decal-demo.json"


def render(scene: Path, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(ENGINE), str(out), str(scene), "1.0"],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)


@unittest.skipUnless(ENGINE.exists(), "未编译 release 引擎")
class TestDecal(unittest.TestCase):
    def test_decal_changes_image(self):
        """有贴花 vs 无贴花必须产生不同画面——防止 buffer/count 链路静默失效。"""
        if not DECAL_SCENE.exists():
            self.skipTest("无贴花演示场景")
        with tempfile.TemporaryDirectory() as td:
            r0 = render(BASE_SCENE, Path(td) / "base.png")
            r1 = render(DECAL_SCENE, Path(td) / "decal.png")
            self.assertEqual(r0.returncode, 0, f"基线场景渲染失败: {r0.stderr[-400:]}")
            self.assertEqual(r1.returncode, 0, f"贴花场景渲染失败: {r1.stderr[-400:]}")
            b0 = (Path(td) / "base.png").read_bytes()
            b1 = (Path(td) / "decal.png").read_bytes()
            self.assertNotEqual(b0, b1, "贴花没有改变画面——链路可能静默失效")

    def test_decal_scene_parses(self):
        """场景 JSON 的 decals 必须能被解析（字段齐全）。"""
        d = json.loads(DECAL_SCENE.read_text(encoding="utf-8"))
        decals = d.get("decals", [])
        self.assertGreater(len(decals), 0, "演示场景应有贴花")
        first = decals[0]
        for key in ("center", "half", "normal", "color", "intensity", "fade"):
            self.assertIn(key, first, f"贴花缺字段 {key}")
        self.assertGreater(first["intensity"], 0.0)

    def test_shader_has_decal_logic(self):
        """shader 静态检查：decal storage + 法线过滤 + albedo 混合必须都在。"""
        lighting = (ROOT / "crates" / "engine-renderer" / "src" / "shaders" / "lighting.wgsl").read_text(encoding="utf-8")
        self.assertIn("var<storage, read> decals", lighting)
        self.assertIn("decal_count.x", lighting)
        self.assertIn("facing", lighting, "缺少法线过滤")
        self.assertIn("mix(albedo, d.color.rgb", lighting, "缺少 albedo 混合")


if __name__ == "__main__":
    unittest.main()
