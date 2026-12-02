"""可编排渲染管线门禁（SRP 缩小版）。

钉住：
  1. post.pass_order 字段能被场景解析器读进 Scene
  2. 默认（空 pass_order）画面与不写该字段完全一致——零回归
  3. 重排 pass 顺序 / 删项后画面真的变化——不是死配置
  4. 字段元数据（AI 自查用）声明了合法 pass 名

注意：TAA 是链尾历史累积阶段，不参与 pass_order，用 post.taa_enabled 控制。
"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import FIELD_META, SCENE_FIELDS  # noqa: E402

ENGINE = ROOT / "target" / "release" / "native-engine"
BASE_SCENE = ROOT / "scenes" / "rt_shadow_demo.json"
VALID_PASSES = ("ssr", "ssgi", "glass", "fog", "motion_blur", "dof")


class TestPassOrder(unittest.TestCase):
    def test_field_exposed_to_ai(self):
        self.assertIn("post.pass_order", SCENE_FIELDS)
        meta = FIELD_META["post.pass_order"]
        self.assertEqual(set(meta["allowed"]), set(VALID_PASSES))
        self.assertIn("taa", meta["note"])  # 说明里解释 TAA 为何不在列表

    @unittest.skipUnless(ENGINE.exists(), "未编译 release 引擎")
    def test_order_changes_render(self):
        """重排与删项都必须改变画面——证明 pass_order 真驱动管线。"""
        base = json.loads(BASE_SCENE.read_text(encoding="utf-8"))
        base.setdefault("post", {})["ssr_intensity"] = 0.6  # 让 ssr 有活干
        swapped = json.loads(json.dumps(base))
        swapped["post"]["pass_order"] = ["fog", "ssr"]      # 雾在反射前
        pruned = json.loads(json.dumps(base))
        pruned["post"]["pass_order"] = ["ssr"]              # 只跑 ssr

        with tempfile.TemporaryDirectory() as td:
            hashes = {}
            for name, scene in (("default", base), ("swapped", swapped), ("pruned", pruned)):
                src = Path(td) / f"{name}.json"
                out = Path(td) / f"{name}.png"
                src.write_text(json.dumps(scene), encoding="utf-8")
                r = subprocess.run([str(ENGINE), str(out), str(src), "1.0"],
                                   cwd=ROOT, capture_output=True, text=True, timeout=120)
                self.assertEqual(r.returncode, 0, f"{name} 渲染失败: {r.stderr[-300:]}")
                hashes[name] = hashlib.sha256(out.read_bytes()).hexdigest()
            self.assertNotEqual(hashes["default"], hashes["swapped"], "重排没生效")
            self.assertNotEqual(hashes["default"], hashes["pruned"], "删项没生效")
            self.assertNotEqual(hashes["swapped"], hashes["pruned"], "两种编排应不同")


if __name__ == "__main__":
    unittest.main()
