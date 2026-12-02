"""语义材质预设闭环：AI 只凭能力查询写出的 .agx 必须能编译 + 渲染出四种材质。

fixture 来自一次真实裸考生测试：子代理读 agx_capabilities 的 v5.6 条目和
field_info("entity.material")，写出四材质展示台，编译通过、渲染出图，
并发现 brick 正面纯灰的 bug（已修：法线感知三平面投影）。

轻量：agxc 编译 + 一次离屏渲染。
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

ANSWER = '''scene "four-materials":
    mood studio
    quality final
    height 3
func _ready():
    add_entity("m_marble", "cube", Vector3(-3, 1.5, 0), scale=Vector3(1.5,1.5,1.5), material="marble")
    add_entity("m_brick", "cube", Vector3(-1, 1.5, 0), scale=Vector3(1.5,1.5,1.5), material="brick")
    add_entity("m_wood", "cube", Vector3(1, 1.5, 0), scale=Vector3(1.5,1.5,1.5), material="wood")
    add_entity("m_terrazzo", "cube", Vector3(3, 1.5, 0), scale=Vector3(1.5,1.5,1.5), material="terrazzo")
    camera.distance = 10
    camera.height = 6.9
    camera.target_y = 1.5
'''

MATERIALS = ("marble", "brick", "wood", "terrazzo")


class TestMaterialLoop(unittest.TestCase):
    def test_capability_discoverable(self):
        self.assertIn("entity.material", SCENE_FIELDS)
        self.assertEqual(set(FIELD_META["entity.material"]["allowed"]),
                         {"none", *MATERIALS})

    @unittest.skipUnless(AGXC.exists(), "未编译 agxc")
    def test_ai_answer_compiles(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "a.agx"
            src.write_text(ANSWER, encoding="utf-8")
            r = subprocess.run([str(AGXC), str(src)], capture_output=True,
                               text=True, timeout=60, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        out = json.loads(r.stdout)
        self.assertTrue(out["ok"], str(out)[:300])
        got = [e.get("material") for e in out["scene"]["entities"]]
        self.assertEqual(got, list(MATERIALS))

    @unittest.skipUnless(AGXC.exists() and ENGINE.exists(), "未编译二进制")
    def test_four_materials_render_distinctly(self):
        """四种材质必须产生四种不同画面——证明不是死配置。"""
        with tempfile.TemporaryDirectory() as td:
            # 用 AI 答案编译出的场景，逐个只留一个实体渲染，比哈希
            src = Path(td) / "a.agx"
            src.write_text(ANSWER, encoding="utf-8")
            cr = subprocess.run([str(AGXC), str(src)], capture_output=True,
                                text=True, timeout=60, cwd=ROOT)
            scene = json.loads(cr.stdout)["scene"]
            hashes = []
            for i, mat in enumerate(MATERIALS):
                one = json.loads(json.dumps(scene))
                one["entities"] = [one["entities"][i]]
                sj = Path(td) / f"{mat}.json"
                sj.write_text(json.dumps(one), encoding="utf-8")
                png = Path(td) / f"{mat}.png"
                rr = subprocess.run([str(ENGINE), str(png), str(sj), "1.0"],
                                    capture_output=True, text=True, timeout=120, cwd=ROOT)
                self.assertEqual(rr.returncode, 0, f"{mat}: {rr.stderr[-300:]}")
                hashes.append(png.read_bytes())
            self.assertEqual(len(set(hashes)), 4, "四种材质应产生四种不同画面")
            # v6.1：哈希不同 ≠ 视觉正确。必须过材质视觉契约（AI 验收实测过的坑）。
            full_png = Path(td) / "full.png"
            sj_full = Path(td) / "full.json"
            sj_full.write_text(json.dumps(scene), encoding="utf-8")
            subprocess.run([str(ENGINE), str(full_png), str(sj_full), "1.0"],
                           capture_output=True, text=True, timeout=120, cwd=ROOT)
            from visual_contract import verify_visuals
            vr = verify_visuals(scene, full_png)
            self.assertTrue(vr["ok"], f"材质视觉契约失败: {vr['failures']}")

    @unittest.skipUnless(AGXC.exists(), "未编译 agxc")
    def test_unknown_material_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bad.agx"
            src.write_text(ANSWER.replace('material="marble"', 'material="gold"'),
                           encoding="utf-8")
            r = subprocess.run([str(AGXC), str(src)], capture_output=True,
                               text=True, timeout=60, cwd=ROOT)
        out = json.loads(r.stdout)
        self.assertFalse(out["ok"])
        self.assertIn("marble", str(out))


if __name__ == "__main__":
    unittest.main()
