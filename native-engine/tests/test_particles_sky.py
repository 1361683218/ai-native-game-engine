"""粒子系统与程序化天空回归测试。

覆盖三层：
1. 数据层：预设完整性、patch 原子性、validate 校验
2. 工具层：MCP 新工具调用 + undo 往返
3. 渲染层：真正跑一次 wgpu，确保 WGSL 能编译（保留字/类型错误只在运行时暴露）
         且日夜循环在不同 time 下确实改变画面
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import (  # noqa: E402
    PARTICLE_PRESETS, SKY_PRESETS, apply_patch, build_emitter,
    new_emitter, validate,
)


def run_requests(requests: list[dict]) -> list[dict]:
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "mcp_server.py")],
        input=payload, capture_output=True, text=True, cwd=ROOT, timeout=120,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def tool_result(resp: dict) -> dict:
    return json.loads(resp["result"]["content"][0]["text"])


def req(rid: int, name: str, args: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


class TestPresets(unittest.TestCase):
    def test_sky_presets_are_complete(self):
        self.assertEqual(set(SKY_PRESETS), {
            "clear-noon", "golden-hour", "blue-hour", "starry-night", "full-day-cycle",
        })
        for name, cfg in SKY_PRESETS.items():
            self.assertTrue(cfg["procedural"], f"{name} 必须开启程序化天空")
            self.assertIn("time_of_day", cfg)
            self.assertIn("cloud_cover", cfg)
            self.assertIn("cycle_speed", cfg)
            self.assertLessEqual(cfg["cloud_cover"], 1.0)

    def test_particle_presets_are_complete(self):
        self.assertEqual(set(PARTICLE_PRESETS), {
            "fireflies", "embers", "snowfall", "dust-motes", "energy-rain",
        })
        for name, cfg in PARTICLE_PRESETS.items():
            self.assertIn(cfg.get("kind", 0), (0, 1, 2, 3))
            self.assertGreater(cfg["count"], 0)
            self.assertEqual(len(cfg["color"]), 3)

    def test_build_emitter_overrides(self):
        e = build_emitter("embers", "torch", {"position": [1, 2, 3], "count": 256})
        self.assertEqual(e["id"], "torch")
        self.assertEqual(e["position"], [1, 2, 3])
        self.assertEqual(e["count"], 256)
        self.assertEqual(e["kind"], 1, "未覆盖字段应保留预设值")
        with self.assertRaises(ValueError):
            build_emitter("embers", overrides={"no_such_field": 1})

    def test_new_emitter_defaults(self):
        e = new_emitter("e")
        self.assertEqual(e["lifetime"], 2.0)
        self.assertEqual(e["direction"], [0.0, 1.0, 0.0])
        self.assertEqual(e["kind"], 0)


class TestPatchAndValidation(unittest.TestCase):
    def setUp(self):
        self.scene = {"name": "t", "entities": [], "lights": [], "post": {}}

    def test_patch_sky_and_particles_atomic(self):
        out = apply_patch(self.scene, {
            "sky_preset": "starry-night",
            "particle_preset": "fireflies",
            "particle_id": "lights",
            "set": {"sky.cloud_cover": 0.2},
        })
        self.assertTrue(out["sky"]["procedural"])
        self.assertEqual(out["sky"]["time_of_day"], 1.0)
        self.assertEqual(out["sky"]["cloud_cover"], 0.2, "set 应覆盖预设")
        self.assertEqual(out["particles"][0]["id"], "lights")
        self.assertEqual(out["particles"][0]["kind"], 0)
        self.assertNotIn("sky", self.scene, "apply_patch 不得修改原场景")
        self.assertNotIn("particles", self.scene)

    def test_patch_add_particles_and_reject_bad_input(self):
        out = apply_patch(self.scene, {"add_particles": [new_emitter("p", count=32)]})
        self.assertEqual(len(out["particles"]), 1)
        with self.assertRaises(ValueError):
            apply_patch(self.scene, {"sky_preset": "no-such-sky"})
        with self.assertRaises(ValueError):
            apply_patch(self.scene, {"particle_preset": "no-such-particle"})

    def test_validate_catches_particle_errors(self):
        bad = new_emitter("a", count=0, kind=9, lifetime=-1)
        problems = validate({"entities": [], "particles": [bad, bad]})
        self.assertTrue(any("count" in p for p in problems))
        self.assertTrue(any("kind" in p for p in problems))
        self.assertTrue(any("lifetime" in p for p in problems))
        self.assertTrue(any("重复" in p for p in problems))

    def test_validate_catches_motion_blur_errors(self):
        bad = {"entities": [], "post": {
            "motion_blur_enabled": True,
            "motion_blur_intensity": 5.0,
            "motion_blur_samples": 100,
        }}
        problems = validate(bad)
        self.assertTrue(any("motion_blur_intensity" in p for p in problems))
        self.assertTrue(any("motion_blur_samples" in p for p in problems))
        self.assertEqual(validate(json.loads((ROOT / "scenes" / "particle-showcase.json").read_text())), [])

    def test_validate_catches_sky_errors(self):
        problems = validate({"entities": [], "sky": {"time_of_day": 99}})
        self.assertTrue(any("time_of_day" in p for p in problems))
        self.assertEqual(validate(json.loads((ROOT / "scenes" / "demo.json").read_text())), [])


class TestMCPTools(unittest.TestCase):
    def test_sky_and_particle_tools_with_undo(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "load_template", {"name": "shrine"}),
            req(2, "sky_presets"),
            req(3, "apply_sky_preset", {"name": "full-day-cycle"}),
            req(4, "particle_presets"),
            req(5, "apply_particle_preset", {"name": "fireflies",
                                              "overrides": {"position": [0, 2, 0]}}),
            req(6, "add_particles", {"id": "embers", "kind": 1, "count": 64}),
            req(7, "scene_state"),
            req(8, "undo"),
            req(9, "scene_state"),
        ])]
        self.assertEqual(results[1]["presets"][0]["name"], "clear-noon")
        self.assertTrue(results[2]["sky"]["procedural"])
        self.assertEqual(results[4]["emitter"]["position"], [0, 2, 0])
        self.assertEqual(results[5]["emitter"]["kind"], 1)
        self.assertEqual(len(results[6]["scene"]["particles"]), 2)
        self.assertEqual(len(results[8]["scene"]["particles"]), 1, "undo 应撤销最后一次添加")
        self.assertEqual(results[8]["scene"]["sky"]["time_of_day"], 5.5, "undo 不应回退天空")

    def test_diagnose_understands_night_sky_and_particles(self):
        from mcp_server import diagnose
        scene = {
            "sky": {"procedural": True, "time_of_day": 22.0, "cycle_speed": 4.8},
            "post": {"auto_exposure": True},
            "particles": [{"id": "p"}],
        }
        d = diagnose(
            {"avg_luma": 48, "color_bins": 60, "tone": [0.8, 0.15, 0.05],
             "grid_luma": [48] * 9, "dominant": []},
            scene,
        )
        self.assertTrue(any("夜景" in s for s in d["suggestions"]))
        self.assertTrue(any("auto_exposure" in s for s in d["suggestions"]),
                        "日夜循环应提示关掉自动曝光")
        self.assertNotIn("sky.time_of_day", d["suggested_patch"].get("set", {}),
                         "夜景是创作选择，诊断不应擅自改成白天")

    def test_capabilities_expose_new_features(self):
        r = tool_result(run_requests([req(1, "list_capabilities")])[0])
        self.assertIn("full-day-cycle", r["sky_presets"])
        self.assertIn("embers", r["particle_presets"])
        self.assertEqual(r["particle_kinds"], ["soft", "ember", "smoke", "star"])
        self.assertIn("Particle", r["render_pipeline"])
        self.assertIn("MotionBlur", r["render_pipeline"])
        self.assertIn("post.motion_blur_enabled", r["scene_fields"])


class TestMotionBlur(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = ROOT / "target" / "debug" / "native-engine"
        if not cls.bin.exists():
            subprocess.run(["cargo", "build"], cwd=ROOT, check=True, capture_output=True)
        cls.tmp = tempfile.TemporaryDirectory()
        src = json.loads((ROOT / "scenes" / "particle-showcase.json").read_text())

        def write_scene(name: str, enabled: bool) -> Path:
            s = json.loads(json.dumps(src))
            s["post"]["motion_blur_enabled"] = enabled
            if enabled:
                s["post"]["motion_blur_intensity"] = 0.9
                s["post"]["motion_blur_samples"] = 16
                s["camera"]["motion_blur_dt"] = 0.1
            p = Path(cls.tmp.name) / name
            p.write_text(json.dumps(s), encoding="utf-8")
            return p

        cls.off_scene = write_scene("off.json", False)
        cls.on_scene = write_scene("on.json", True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def render_stats(self, scene: Path, tag: str) -> dict:
        png = Path(self.tmp.name) / f"{tag}.png"
        r = subprocess.run([str(self.bin), str(png), str(scene), "2.0"],
                           cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = next((l for l in r.stdout.splitlines() if l.startswith("STATS_JSON:")), "")
        self.assertTrue(line, f"缺少渲染统计: {r.stdout}")
        return json.loads(line.split(":", 1)[1])

    def test_motion_blur_changes_frame_and_shader_compiles(self):
        off = self.render_stats(self.off_scene, "mb-off")
        on = self.render_stats(self.on_scene, "mb-on")
        self.assertNotEqual(off["dominant"], on["dominant"],
                            "快速运镜下开运动模糊应改变画面")
        self.assertNotEqual(off["grid_luma"], on["grid_luma"])


class TestRealRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = ROOT / "target" / "debug" / "native-engine"
        if not cls.bin.exists():
            subprocess.run(["cargo", "build"], cwd=ROOT, check=True, capture_output=True)
        cls.tmp = tempfile.TemporaryDirectory()
        src = json.loads((ROOT / "scenes" / "demo.json").read_text())
        src["sky"] = dict(SKY_PRESETS["full-day-cycle"])
        src["particles"] = [build_emitter("embers", overrides={"position": [0.0, 0.4, 0.0]})]
        cls.scene_path = Path(cls.tmp.name) / "scene.json"
        cls.scene_path.write_text(json.dumps(src), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def render_stats(self, time: float, tag: str) -> dict:
        png = Path(self.tmp.name) / f"{tag}.png"
        r = subprocess.run(
            [str(self.bin), str(png), str(self.scene_path), str(time)],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(png.exists(), "渲染 PNG 未生成")
        line = next((l for l in r.stdout.splitlines() if l.startswith("STATS_JSON:")), "")
        self.assertTrue(line, f"缺少渲染统计: {r.stdout}")
        return json.loads(line.split(":", 1)[1])

    def test_shaders_compile_and_day_cycle_changes_frame(self):
        # 这两个 WGSL 只有真实渲染才会编译；过往踩过 meta/target 保留字坑
        dawn = self.render_stats(0.0, "dawn")
        dusk = self.render_stats(2.6, "dusk")
        self.assertGreater(dawn["color_bins"], 20)
        self.assertNotEqual(dawn["avg_luma"], dusk["avg_luma"],
                            "日夜循环应改变画面亮度")
        self.assertNotEqual(dawn["dominant"], dusk["dominant"],
                            "日夜循环应改变画面主色")


if __name__ == "__main__":
    unittest.main()
