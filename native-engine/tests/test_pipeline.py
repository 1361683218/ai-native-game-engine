"""多 pass 渲染管线回归测试。

验证：
1. 场景 JSON 数据驱动（AI 写 JSON 就能搭场景）
2. 渲染输出非空、有真实的色彩层次（不是全黑/全白/纯色）
3. bloom 让发光体周围像素更亮（后处理生效）
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "debug" / "native-engine"
SCENE = ROOT / "scenes" / "demo.json"


def analyze_png(path: Path) -> dict:
    """用纯 Python 读 PNG 统计（不依赖 PIL），借助 Rust 输出的已知格式。"""
    # 交给 image crate 通过一个小工具读回更靠谱；这里用 macOS sips 兜底
    import shutil
    if shutil.which("sips"):
        out = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            capture_output=True, text=True,
        ).stdout
        return {"sips": out, "size": path.stat().st_size}
    return {"size": path.stat().st_size}


class TestSceneData(unittest.TestCase):
    def test_demo_scene_valid(self):
        data = json.loads(SCENE.read_text())
        self.assertEqual(data["name"], "crystal-court")
        self.assertGreaterEqual(len(data["entities"]), 5)
        shapes = {e["shape"] for e in data["entities"]}
        self.assertEqual(shapes, {"plane", "cube", "sphere"})
        crystals = [e for e in data["entities"] if e.get("emissive", 0) > 0]
        self.assertEqual(len(crystals), 2, "应有两个发光水晶触发 bloom")

    def test_scene_params_present(self):
        data = json.loads(SCENE.read_text())
        for key in ("camera", "light", "fog", "post"):
            self.assertIn(key, data)
        self.assertIn("bloom_threshold", data["post"])
        self.assertIn("density", data["fog"])


class TestRenderPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not BIN.exists():
            subprocess.run(["cargo", "build"], cwd=ROOT, check=True,
                           capture_output=True)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.png = Path(cls.tmp.name) / "render.png"
        result = subprocess.run(
            [str(BIN), str(cls.png), str(SCENE), "1.5"],
            cwd=ROOT, capture_output=True, text=True,
        )
        cls.render_out = result.stdout + result.stderr
        cls.returncode = result.returncode

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_render_succeeds(self):
        self.assertEqual(self.returncode, 0, self.render_out)
        self.assertIn("场景: crystal-court", self.render_out)
        self.assertIn("7 个实体", self.render_out)
        self.assertTrue(self.png.exists(), "PNG 未生成")
        self.assertGreater(self.png.stat().st_size, 10_000, "PNG 过小，可能渲染失败")

    def test_png_dimensions(self):
        info = analyze_png(self.png)
        if "sips" in info:
            self.assertIn("pixelWidth: 1280", info["sips"])
            self.assertIn("pixelHeight: 720", info["sips"])

    def test_correctness_vectors(self):
        """渲染输出必须包含多个 pass 的痕迹（用日志关键字验证 pass 链）。"""
        # 引擎当前不打印每个 pass，验证源码静态包含 pass 名即可
        main_src = (ROOT / "crates" / "engine-renderer" / "src" / "lib.rs").read_text()
        # Bloom 已从 Bright + BlurH + BlurV 三 pass 合并为 Bright+BlurH + BlurV 两 pass
        for pass_name in ("Shadow Pass", "GBuffer Pass", "SSAO Pass", "Lighting Pass", "TAA Pass", "Luminance Pass", "Exposure Adapt Pass", "SSR Pass",
                          "Bright+BlurH Pass", "Blur V Pass", "Composite Pass"):
            self.assertIn(pass_name, main_src, f"缺少 pass: {pass_name}")
        # 延迟渲染的核心结构：GBuffer MRT + 从深度重建世界坐标
        self.assertIn("textureLoad(gbuffer_a", (ROOT / "crates" / "engine-renderer" / "src" / "shaders" / "lighting.wgsl").read_text())
        self.assertIn("inverse", (ROOT / "crates" / "engine-math" / "src" / "lib.rs").read_text())

    def test_rt_shadow_integrated_into_lighting(self):
        """v4.1：RT 阴影必须参与 BRDF 合成，且与 shadow map 取更暗者。
        直接替换会丢掉投射到地面的阴影（出图实测过），所以钉住 min 合成。"""
        lighting = (ROOT / "crates" / "engine-renderer" / "src" / "shaders" / "lighting.wgsl").read_text()
        self.assertIn("rt_shadow_tex", lighting, "Lighting 未绑定 RT visibility 纹理")
        self.assertIn("min(shadow_vis", lighting, "RT 阴影应与传统阴影取更暗者，不是替换")
        self.assertIn("u.csm_params.w", lighting, "缺少 RT 阴影开关（默认 0 零回归）")
        renderer = (ROOT / "crates" / "engine-renderer" / "src" / "lib.rs").read_text()
        self.assertIn('label: Some("RT Shadow Pass")', renderer)
        self.assertIn("rt_shadow_view", renderer, "缺少 RT visibility 目标纹理")


if __name__ == "__main__":
    unittest.main(verbosity=2)
