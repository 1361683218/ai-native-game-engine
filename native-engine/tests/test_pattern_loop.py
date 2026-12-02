"""程序化图案闭环：AI 只凭能力查询写出的 .agx 必须能编译 + 渲染出图案。

fixture 来自一次真实裸考生测试：子代理读 agx_capabilities 的 v5.5 条目和
field_info("entity.pattern")，没读 AGX_LANG.md（当时还没写），一次编译通过、
渲染出图、图案可见。这里把它固化，确保以后改动不破坏这条链。

轻量：只跑 agxc 编译 + 一次离屏渲染。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import FIELD_META, SCENE_FIELDS  # noqa: E402

AGXC = ROOT / "target" / "release" / "agxc"
ENGINE = ROOT / "target" / "release" / "native-engine"

ANSWER = '''scene "checker-pattern-showroom":
    quality final
    mood day
    height 6

func _ready():
    add_entity("floor", "plane", Vector3(0, 0, 0), scale=Vector3(30, 1, 30), color=Vector3(0.85, 0.85, 0.85), pattern="checker", pattern_scale=3)
    add_entity("hero", "cube", Vector3(0, 2, 0), scale=Vector3(4, 4, 4), color=Vector3(0.95, 0.35, 0.2), pattern="stripe", pattern_scale=2)
    frame_subject("hero")
    camera.distance = 16
    camera.height = 9
    camera.target_y = 2
    camera.fov = 55
'''


class TestPatternLoop(unittest.TestCase):
    def test_capability_discoverable(self):
        self.assertIn("entity.pattern", SCENE_FIELDS)
        meta = FIELD_META["entity.pattern"]
        self.assertEqual(set(meta["allowed"]), {"none", "checker", "stripe", "noise"})

    @unittest.skipUnless(AGXC.exists(), "未编译 agxc")
    def test_ai_answer_compiles_with_patterns(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "answer.agx"
            src.write_text(ANSWER, encoding="utf-8")
            r = subprocess.run([str(AGXC), str(src)], capture_output=True,
                               text=True, timeout=60, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        out = json.loads(r.stdout)
        self.assertTrue(out["ok"], str(out)[:300])
        ents = out["scene"]["entities"]
        self.assertEqual(ents[0]["pattern"], "checker")
        self.assertEqual(ents[0]["pattern_scale"], 3.0)
        self.assertEqual(ents[1]["pattern"], "stripe")
        self.assertEqual(ents[1]["pattern_scale"], 2.0)

    @unittest.skipUnless(AGXC.exists() and ENGINE.exists(), "未编译二进制")
    def test_ai_answer_renders(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "answer.agx"
            src.write_text(ANSWER, encoding="utf-8")
            cr = subprocess.run([str(AGXC), str(src)], capture_output=True,
                                text=True, timeout=60, cwd=ROOT)
            scene = json.loads(cr.stdout)["scene"]
            sj = Path(td) / "scene.json"
            sj.write_text(json.dumps(scene), encoding="utf-8")
            png = Path(td) / "out.png"
            rr = subprocess.run([str(ENGINE), str(png), str(sj), "1.0"],
                                capture_output=True, text=True, timeout=120, cwd=ROOT)
            self.assertEqual(rr.returncode, 0, rr.stderr[-300:])
            self.assertGreater(png.stat().st_size, 1000)

    @unittest.skipUnless(AGXC.exists(), "未编译 agxc")
    def test_bad_pattern_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bad.agx"
            src.write_text(ANSWER.replace('pattern="checker"', 'pattern="checkers"'),
                           encoding="utf-8")
            r = subprocess.run([str(AGXC), str(src)], capture_output=True,
                               text=True, timeout=60, cwd=ROOT)
        out = json.loads(r.stdout)
        self.assertFalse(out["ok"])
        self.assertIn("checker", str(out))


if __name__ == "__main__":
    unittest.main()
