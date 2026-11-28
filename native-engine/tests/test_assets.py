"""资产库回归：CC0 模型全部可加载、AI 加模型自动缩放、陈列馆模板可渲染。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import (  # noqa: E402
    MODELS, MODEL_ROTATIONS, MODEL_SCALES, apply_patch, blank_scene,
    build_template, template_names, validate,
)


class TestAssetLibrary(unittest.TestCase):
    def test_bundled_assets_exist(self):
        self.assertGreaterEqual(len(MODELS), 6)
        for name, rel in MODELS.items():
            path = ROOT / rel
            self.assertTrue(path.exists(), f"缺少模型 {name}: {path}")
            self.assertIn(path.suffix, (".gltf", ".glb"), "引擎原生支持 glTF/GLB 两种格式")
            license_path = path.parent / "LICENSE.txt"
            self.assertTrue(license_path.exists(), f"缺少 {name} 的许可证声明")
            text = license_path.read_text(encoding="utf-8")
            self.assertTrue("CC0" in text or "Creative Commons" in text,
                            f"{name} 许可证未声明授权类型")

    def test_gltf_references_resolve(self):
        for name, rel in MODELS.items():
            path = ROOT / rel
            if path.suffix == ".glb":
                continue  # GLB 是二进制容器，buffer/贴图内嵌，无外部 uri 可查
            gltf = json.loads(path.read_text(encoding="utf-8"))
            uris = [b["uri"] for b in gltf.get("buffers", []) if b.get("uri")]
            uris += [i["uri"] for i in gltf.get("images", []) if i.get("uri")]
            for uri in uris:
                self.assertTrue((path.parent / uri).exists(), f"{name} 缺资源 {uri}")

    def test_ai_add_model_auto_scale(self):
        scene = blank_scene("model-test")
        patched = apply_patch(scene, {"add_entities": [
            {"id": "scifi", "model": "scifi-helmet"},
            {"id": "bottle", "model": "water-bottle"},
        ]})
        self.assertFalse(validate(patched))
        by_id = {e["id"]: e for e in patched["entities"]}
        self.assertEqual(by_id["scifi"]["scale"],
                         [MODEL_SCALES["scifi-helmet"]] * 3)
        self.assertEqual(by_id["bottle"]["rotation"], MODEL_ROTATIONS["water-bottle"])
        self.assertIn("SciFiHelmet", by_id["scifi"]["model"])

    def test_gallery_template(self):
        self.assertIn("asset-gallery", template_names())
        scene = build_template("asset-gallery")
        self.assertFalse(validate(scene))
        models = [e for e in scene["entities"] if e.get("model")]
        self.assertGreaterEqual(len(models), 5)

    def test_all_models_render(self):
        """逐个加进场景渲染，确认高模 u32 索引与纹理路径都能跑通。"""
        bin_path = ROOT / "target" / "release" / "native-engine"
        if not bin_path.exists():
            self.skipTest("未编译 release 二进制")
        for name in MODELS:
            with self.subTest(model=name):
                scene = blank_scene("asset-probe", "studio")
                scene["entities"] = [e for e in scene["entities"] if e["id"] == "ground"]
                s = MODEL_SCALES.get(name, 1.0)
                scene["entities"].append({
                    "id": "hero", "shape": "cube", "model": MODELS[name],
                    "position": [0, 1.0, 0], "scale": [s, s, s],
                    "rotation": MODEL_ROTATIONS.get(name, [0, 0, 0]),
                    "metallic": 0.0, "roughness": 0.5, "emissive": 0.0, "spin": 0.0,
                })
                scene_path = ROOT / "projects" / "_asset_probe.json"
                if not scene_path.parent.exists():
                    scene_path.parent.mkdir()
                scene_path.write_text(json.dumps(scene), encoding="utf-8")
                out = ROOT / "projects" / "_asset_probe.png"
                r = subprocess.run(
                    [str(bin_path), str(out), str(scene_path), "1.5"],
                    cwd=ROOT, capture_output=True, text=True, timeout=90,
                )
                self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
                self.assertIn("加载 glTF 模型", r.stdout)
                self.assertGreater(out.stat().st_size, 10_000)


if __name__ == "__main__":
    unittest.main()


class TestLargeScene(unittest.TestCase):
    def test_fortress_scene_is_valid(self):
        scene_path = ROOT / "scenes" / "fortress.json"
        if not scene_path.exists():
            self.skipTest("未生成城堡场景")
        scene = json.loads(scene_path.read_text(encoding="utf-8"))
        self.assertFalse(validate(scene))
        modules = [e for e in scene["entities"] if e.get("model")]
        self.assertGreaterEqual(len(modules), 20)
        self.assertTrue(all(e.get("primitive") is not None for e in modules))
        self.assertTrue(all(e.get("ignore_node_transform") for e in modules))

    def test_fortress_renders(self):
        scene_path = ROOT / "scenes" / "fortress.json"
        bin_path = ROOT / "target" / "release" / "native-engine"
        if not scene_path.exists() or not bin_path.exists():
            self.skipTest("未生成城堡场景或未编译")
        out = ROOT / "projects" / "_fortress_test.png"
        r = subprocess.run(
            [str(bin_path), str(out), str(scene_path), "3.0"],
            cwd=ROOT, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
        self.assertIn("45 submesh", r.stdout)
        self.assertTrue(out.stat().st_size > 10_000)

    def test_fortress_ground_texture(self):
        scene_path = ROOT / "scenes" / "fortress.json"
        if not scene_path.exists():
            self.skipTest("未生成城堡场景")
        scene = json.loads(scene_path.read_text(encoding="utf-8"))
        ground = next(e for e in scene["entities"] if e["shape"] == "plane")
        tex = ground.get("texture")
        self.assertTrue(tex, "地面应带石砖贴图")
        self.assertTrue((ROOT / tex).exists(), f"贴图不存在: {tex}")


class TestEnvironmentMap(unittest.TestCase):
    def test_hdri_assets_exist(self):
        from PIL import Image
        hdri = ROOT / "assets" / "hdri"
        self.assertTrue((hdri / "aarfontein_dusk_1k.hdr").exists(), "缺少暮色 HDRI 源文件")
        tex = hdri / "aarfontein_dusk_1k.png"
        self.assertTrue(tex.exists(), "缺少 HDRI tonemapped 贴图")
        with Image.open(tex) as im:
            self.assertEqual(im.size, (1024, 512))

    def test_sanctum_enables_hdri(self):
        p = ROOT / "scenes" / "sanctum.json"
        if not p.exists():
            self.skipTest("未生成神殿场景")
        scene = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(scene.get("env_map"), "assets/hdri/aarfontein_dusk_1k.png")
        self.assertGreater(scene.get("env_intensity", 0), 0)
        self.assertFalse(validate(scene))

    def test_existing_scenes_do_not_force_hdri(self):
        """未声明 env_map 的存量场景不应被 HDRI 改变默认外观。"""
        for name in ("asset_gallery", "fortress", "cinematic_shrine_v2"):
            p = ROOT / "scenes" / f"{name}.json"
            if p.exists():
                scene = json.loads(p.read_text(encoding="utf-8"))
                self.assertNotIn("env_map", scene, f"{name} 不应被强制启用 HDRI")


class TestSkeletalAnimation(unittest.TestCase):
    def test_fox_asset_complete(self):
        fox = ROOT / "assets" / "models" / "Fox"
        for f in ("Fox.gltf", "Fox.bin", "Texture.png", "LICENSE.txt"):
            self.assertTrue((fox / f).exists(), f"缺少 {f}")

    def test_fox_scene_has_animation_fields(self):
        p = ROOT / "scenes" / "fox-run.json"
        if not p.exists():
            self.skipTest("未生成狐狸动画场景")
        scene = json.loads(p.read_text(encoding="utf-8"))
        self.assertFalse(validate(scene))
        fox = next(e for e in scene["entities"] if e["id"] == "fox")
        self.assertEqual(fox["animation"], "Run")
        self.assertGreater(fox["animation_speed"], 0)
        self.assertIn("Fox", fox["model"])


class TestGlassPass(unittest.TestCase):
    def test_glass_scene_has_material_params(self):
        p = ROOT / "scenes" / "glass-orbit.json"
        if not p.exists():
            self.skipTest("未生成玻璃演示场景")
        scene = json.loads(p.read_text(encoding="utf-8"))
        self.assertFalse(validate(scene), validate(scene))
        glass = [e for e in scene["entities"] if e.get("glass", 0) > 0]
        self.assertGreaterEqual(len(glass), 1)
        self.assertGreater(scene["post"].get("glass_ior", 0), 1.0)
        self.assertGreater(scene["post"].get("glass_thickness", 0), 0)

    def test_glass_scene_renders(self):
        p = ROOT / "scenes" / "glass-orbit.json"
        binary = ROOT / "target" / "release" / "native-engine"
        if not p.exists() or not binary.exists():
            self.skipTest("未生成玻璃场景或未编译")
        out = ROOT / "projects" / "_glass_test.png"
        r = subprocess.run(
            [str(binary), str(out), str(p), "3.2"],
            cwd=ROOT, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
        self.assertIn("STATS_JSON", r.stdout)  # 编译了 Glass shader 并渲染成功
        self.assertTrue(out.stat().st_size > 10_000)

    def test_existing_scenes_have_no_glass(self):
        """存量场景没有 glass 字段 → Glass pass 直通，外观不变。"""
        for name in ("sanctum", "asset_gallery", "fortress", "cinematic_shrine_v2"):
            p = ROOT / "scenes" / f"{name}.json"
            if p.exists():
                scene = json.loads(p.read_text(encoding="utf-8"))
                self.assertFalse(any(e.get("glass", 0) > 0 for e in scene["entities"]),
                                 f"{name} 不应含玻璃实体")


class TestSSGI(unittest.TestCase):
    def test_ssgi_scene_has_params(self):
        p = ROOT / "scenes" / "ssgi-room.json"
        if not p.exists():
            self.skipTest("未生成 SSGI 场景")
        scene = json.loads(p.read_text(encoding="utf-8"))
        self.assertFalse(validate(scene), validate(scene))
        self.assertGreater(scene["post"].get("ssgi_intensity", 0), 0)
        self.assertGreater(scene["post"].get("ssgi_distance", 0), 0)

    def test_ssgi_scene_renders(self):
        p = ROOT / "scenes" / "ssgi-room.json"
        binary = ROOT / "target" / "release" / "native-engine"
        if not p.exists() or not binary.exists():
            self.skipTest("未生成 SSGI 场景或未编译")
        out = ROOT / "projects" / "_ssgi_test.png"
        r = subprocess.run(
            [str(binary), str(out), str(p), "1.5"],
            cwd=ROOT, capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
        self.assertIn("STATS_JSON", r.stdout)  # 三个 SSGI shader 都编译并运行成功
        self.assertTrue(out.stat().st_size > 10_000)

    def test_existing_scenes_ssgi_off(self):
        """存量场景没显式开 SSGI → intensity=0 → composite 直通，画面不变。"""
        for name in ("glass-orbit", "asset_gallery", "fortress", "cinematic_shrine_v2"):
            p = ROOT / "scenes" / f"{name}.json"
            if p.exists():
                scene = json.loads(p.read_text(encoding="utf-8"))
                self.assertEqual(scene["post"].get("ssgi_intensity", 0), 0,
                                 f"{name} 不应默认启用 SSGI")
