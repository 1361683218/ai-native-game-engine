"""AI 新能力闭环：三个新能力必须在 AGX 语言层可用——AI 写 .agx 就够，不必跳出语言。

这个闭环来自一次真实裸考生测试：子代理读文档后报告"组件系统和 pass_order
在 .agx 里写不出来，只能用 MCP 工具"，暴露了能力割裂。本测试钉住修复结果：
  - add_component("id", "light"|"emitter", key=value...) 编译进 entities[].components
  - post.pass_order = ["fog", "ssr"] 编译进 scene.post.pass_order
  - yield_wait(sec) 在 _update 里真挂起（时序由 test_yield.py 覆盖）
  - 编译出的场景能真渲染出图

轻量：只跑 agxc 编译 + 一次离屏渲染，不跑全量门禁。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target" / "release" / "agxc"
ENGINE = ROOT / "target" / "release" / "native-engine"

# AI 考生视角：只写 .agx，三个新能力都在语言层
ANSWER = '''scene "neon-night-show":
    mood night
    height 6
    quality draft

func _ready():
    add_entity("hero", "cube", Vector3(0, 0, 0), scale=Vector3(3, 3, 3))
    frame_subject("hero")
    add_component("hero", "light", color=Vector3(1, 0, 0), radius=8, intensity=12)
    post.ssr_intensity = 0.6
    post.pass_order = ["fog", "ssr"]

func _update(dt):
    print("phase1")
    yield_wait(0.3)
    print("phase2")
'''


class TestAINewCapabilityLoop(unittest.TestCase):
    @unittest.skipUnless(AGXC.exists(), "未编译 agxc")
    def test_all_new_capabilities_in_agx(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "answer.agx"
            src.write_text(ANSWER, encoding="utf-8")
            r = subprocess.run([str(AGXC), str(src)], capture_output=True,
                               text=True, timeout=60, cwd=ROOT)
        self.assertEqual(r.returncode, 0, f"agxc 失败: {r.stderr[-300:]}")
        out = json.loads(r.stdout)
        self.assertTrue(out["ok"], f"编译失败: {out}")
        scene = out["scene"]
        comps = scene["entities"][0].get("components", [])
        self.assertTrue(comps, "add_component 没进场景 JSON")
        self.assertEqual(comps[0]["type"], "light")
        self.assertEqual(comps[0]["color"], [1.0, 0.0, 0.0])
        self.assertEqual(scene["post"].get("pass_order"), ["fog", "ssr"],
                         "post.pass_order 没进场景 JSON")

    @unittest.skipUnless(AGXC.exists() and ENGINE.exists(), "未编译二进制")
    def test_generated_scene_renders(self):
        """编译出的场景必须能真渲染出图——不是只生成了漂亮的 JSON。"""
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
            self.assertEqual(rr.returncode, 0, f"渲染失败: {rr.stderr[-300:]}")
            self.assertGreater(png.stat().st_size, 1000, "出图文件过小")


if __name__ == "__main__":
    unittest.main()
