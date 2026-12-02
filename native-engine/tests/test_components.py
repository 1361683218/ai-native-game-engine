"""组件系统门禁：挂上去必须真生效，不能是 scene.subject 那种死元数据。

钉住：
  1. 工具 add_component 挂在实体上，reflect 能看见
  2. 组件在引擎加载时展开为场景级光源/粒子 —— 渲染画面真的变化
  3. 未知组件类型被拒绝，位置缺省继承宿主实体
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
import mcp_server  # noqa: E402

ENGINE = ROOT / "target" / "release" / "native-engine"
BASE_SCENE = ROOT / "scenes" / "rt_shadow_demo.json"


class TestComponents(unittest.TestCase):
    def test_add_component_and_reflect(self):
        mcp_server.handle_tool("new_scene", {"name": "comp-probe"})
        mcp_server.handle_tool("add_entity", {"id": "hero", "shape": "cube"})
        r = mcp_server.handle_tool("add_component", {
            "entity_id": "hero", "type": "light",
            "params": {"color": [1, 0, 0], "intensity": 20.0},
        })
        self.assertTrue(r["ok"])
        self.assertEqual(r["component_count"], 1)
        refl = mcp_server.handle_tool("reflect", {"entity_id": "hero"})
        comp = refl["fields"].get("components")
        self.assertIsNotNone(comp, "反射必须能看见挂的组件")
        self.assertEqual(comp["value"][0]["type"], "light")

    def test_unknown_type_rejected(self):
        mcp_server.handle_tool("new_scene", {"name": "comp-probe"})
        mcp_server.handle_tool("add_entity", {"id": "hero", "shape": "cube"})
        r = mcp_server.handle_tool("add_component", {"entity_id": "hero", "type": "script"})
        self.assertFalse(r["ok"])
        # 框架层的 enum 校验先于 dispatch 拦下——返回 allowed 而非 suggest，更好
        self.assertIn("light", r.get("allowed", r.get("suggest", [])))

    def test_missing_entity_rejected(self):
        mcp_server.handle_tool("new_scene", {"name": "comp-probe"})
        r = mcp_server.handle_tool("add_component", {"entity_id": "nobody", "type": "light"})
        self.assertFalse(r["ok"])
        self.assertIn("next", r)

    @unittest.skipUnless(ENGINE.exists(), "未编译 release 引擎")
    def test_component_changes_render(self):
        """端到端：实体挂光源组件后，画面哈希必须变——证明不是死元数据。"""
        base = json.loads(BASE_SCENE.read_text(encoding="utf-8"))
        with_comp = json.loads(json.dumps(base))
        # 给 ground 挂一个强红光源，位置缺省继承实体的 [0,-0.5,0]
        with_comp["entities"][0]["components"] = [{
            "type": "light", "color": [1.0, 0.1, 0.1],
            "radius": 12.0, "intensity": 40.0,
        }]
        with tempfile.TemporaryDirectory() as td:
            p_base = Path(td) / "base.json"
            p_comp = Path(td) / "comp.json"
            p_base.write_text(json.dumps(base), encoding="utf-8")
            p_comp.write_text(json.dumps(with_comp), encoding="utf-8")
            hashes = []
            for src, name in ((p_base, "base.png"), (p_comp, "comp.png")):
                out = Path(td) / name
                r = subprocess.run([str(ENGINE), str(out), str(src), "1.0"],
                                   cwd=ROOT, capture_output=True, text=True, timeout=120)
                self.assertEqual(r.returncode, 0, f"渲染失败: {r.stderr[-300:]}")
                hashes.append(hashlib.sha256(out.read_bytes()).hexdigest())
            self.assertNotEqual(hashes[0], hashes[1],
                                "组件没改变画面——展开链路可能静默失效")


if __name__ == "__main__":
    unittest.main()
