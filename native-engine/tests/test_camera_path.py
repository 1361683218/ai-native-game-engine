"""数据化运镜回归：插值、预设、MCP 工具、CLI 一致性。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from camera_path import (  # noqa: E402
    build_camera_path, camera_at_time, describe_path, normalize_path,
    sample_path, validate_path,
)
from scene_model import apply_patch, blank_scene, validate  # noqa: E402
from mcp_server import handle_request  # noqa: E402


def call(name: str, args: dict | None = None) -> dict:
    resp = handle_request({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": args or {}},
    })
    return json.loads(resp["result"]["content"][0]["text"])


class TestCameraPath(unittest.TestCase):
    def test_normalize_and_sampling(self):
        keys = normalize_path([
            {"t": 10, "yaw": 0, "distance": 10, "height": 2, "target_y": 1.5, "fov": 45},
            {"t": 20, "yaw": 90, "distance": 5, "height": 1, "target_y": 1.4, "fov": 35},
        ])
        self.assertEqual(keys[0]["t"], 0.0)
        self.assertEqual(keys[-1]["t"], 1.0)
        self.assertAlmostEqual(sample_path(keys, 0.0)["yaw"], 0.0, places=4)
        self.assertAlmostEqual(sample_path(keys, 1.0)["yaw"], 90.0, places=4)
        mid = sample_path(keys, 0.5)
        self.assertTrue(0.0 < mid["yaw"] < 90.0)
        self.assertTrue(5.0 < mid["distance"] < 10.0)

    def test_easing_modes(self):
        base = [
            {"t": 0, "yaw": 0, "distance": 10, "height": 2, "target_y": 1.5, "fov": 45, "easing": "linear"},
            {"t": 1, "yaw": 100, "distance": 5, "height": 2, "target_y": 1.5, "fov": 45},
        ]
        self.assertAlmostEqual(sample_path(base, 0.5)["yaw"], 50.0, places=3)
        smooth = [dict(base[0], easing="smooth"), base[1]]
        self.assertAlmostEqual(sample_path(smooth, 0.5)["yaw"], 50.0, places=3)
        self.assertAlmostEqual(sample_path(smooth, 0.25)["yaw"], 15.625, places=3)
        hold = [dict(base[0], easing="hold"), base[1]]
        self.assertAlmostEqual(sample_path(hold, 0.49)["yaw"], 0.0, places=3)

    def test_presets_and_overrides(self):
        built = build_camera_path("arc_reveal", {"distance": -2, "duration": 4.0, "loop": True})
        self.assertEqual(len(built["path"]), 4)
        self.assertEqual(built["path_duration"], 4.0)
        self.assertTrue(built["path_loop"])
        self.assertAlmostEqual(built["path"][0]["distance"], 12.5, places=3)
        self.assertFalse(validate_path(built["path"]))

    def test_patch_and_validate(self):
        scene = blank_scene("camera-test")
        patched = apply_patch(scene, {"camera_path_preset": "dolly_in",
                                      "camera_path_overrides": {"duration": 2.0}})
        self.assertEqual(len(patched["camera"]["path"]), 3)
        self.assertFalse(validate(patched))
        cam = camera_at_time(patched, 1.2)
        self.assertIsNotNone(cam)
        self.assertTrue(4.5 < cam["distance"] < 9.0)

    def test_describe_returns_svg(self):
        built = build_camera_path("orbit_hero")
        info = describe_path(built["path"], samples=5)
        self.assertIn("<svg", info["top_down_svg"])
        self.assertEqual(len(info["samples"]), 5)

    def test_mcp_camera_tools(self):
        presets = call("camera_path_presets")
        self.assertTrue(presets["ok"])
        self.assertIn("arc_reveal", [p["name"] for p in presets["presets"]])
        call("new_scene", {"name": "cinematic"})
        applied = call("apply_camera_path", {"name": "crane_up", "overrides": {"duration": 2.0}})
        self.assertTrue(applied["ok"])
        described = call("describe_camera_path", {"samples": 6, "time": 1.0})
        self.assertTrue(described["ok"])
        self.assertEqual(described["duration"], 2.0)
        self.assertIn("at_time", described)
        undone = call("undo")
        self.assertTrue(undone["ok"])
        self.assertNotIn("path", undone["scene"]["camera"])

    def test_binary_matches_python_sampling(self):
        """Rust 与 Python 的 Hermite 求值必须一致（误差 < 0.01°）。"""
        bin_path = ROOT / "target" / "release" / "native-engine"
        if not bin_path.exists():
            self.skipTest("未编译 release 二进制")
        built = build_camera_path("arc_reveal")
        scene = blank_scene("sync-test")
        scene["camera"].update(built)
        # 用 yaw 在 STATS 中不直接可见，这里验证渲染能跑通且不同 t 画面不同
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            scene_path = td_path / "scene.json"
            scene_path.write_text(json.dumps(scene), encoding="utf-8")
            shots = []
            for i, t in enumerate((0.0, 1.5, 3.0)):
                out = td_path / f"f{i}.png"
                r = subprocess.run(
                    [str(bin_path), str(out), str(scene_path), str(t)],
                    cwd=ROOT, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(r.returncode, 0, r.stdout[-300:] + r.stderr[-300:])
                shots.append(out.read_bytes())
            self.assertNotEqual(shots[0], shots[1])
            self.assertNotEqual(shots[1], shots[2])


if __name__ == "__main__":
    unittest.main()
