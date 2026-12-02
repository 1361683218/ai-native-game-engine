"""v7.0 人类场景编辑器：bridge 接口 + 人机双向闭环。

不依赖服务进程——直接 import scene_editor 的 Handler 逻辑不可行（HTTP），
改为测它依赖的两块：
1) set_entity MCP 工具（人和编辑器改实体字段的对等入口）
2) 场景导出的 JSON 能被 load_scene 读回（闭环的契约）

轻量：纯 Python，不启动引擎、不跑全量。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server as m  # noqa: E402

SAMPLE = {
    "name": "editor-test", "mood": "studio",
    "camera": {"distance": 14, "height": 7.5, "target_y": 1.5, "fov": 50},
    "light": {"intensity": 2.5}, "fog_density": 0.0, "post": {"exposure": 1.3},
    "entities": [
        {"id": "a", "shape": "cube", "position": [-3.5, 1.5, 0], "scale": [2, 2, 2],
         "recipe": "noise", "recipe_hue1": 200, "recipe_hue2": 30},
        {"id": "b", "shape": "cube", "position": [3.5, 1.5, 0], "scale": [2, 2, 2],
         "recipe": "cells", "recipe_hue1": 120, "recipe_hue2": 280},
    ],
}


class TestSetEntity(unittest.TestCase):
    def test_tool_registered(self):
        names = [t["name"] for t in m.TOOLS]
        self.assertIn("set_entity", names)

    def test_set_entity_changes_field_and_index(self):
        m._current = json.loads(json.dumps(SAMPLE))
        r = m.handle_tool("set_entity", {"id": "a", "set": {"recipe_hue1": 300, "scale.0": 2.5}})
        self.assertTrue(r["ok"], str(r))
        a = next(e for e in m._current["entities"] if e["id"] == "a")
        self.assertEqual(a["recipe_hue1"], 300)
        self.assertEqual(a["scale"], [2.5, 2, 2])

    def test_set_entity_unknown_id_guidance(self):
        m._current = json.loads(json.dumps(SAMPLE))
        r = m.handle_tool("set_entity", {"id": "ghost", "set": {"x": 1}})
        self.assertFalse(r["ok"])
        self.assertIn("next", r)
        self.assertIn("suggest", r)

    def test_set_entity_rejects_bad_index(self):
        m._current = json.loads(json.dumps(SAMPLE))
        r = m.handle_tool("set_entity", {"id": "a", "set": {"position.9": 1}})
        self.assertFalse(r["ok"])

    def test_undo_restores(self):
        m._current = json.loads(json.dumps(SAMPLE))
        m.handle_tool("set_entity", {"id": "a", "set": {"recipe_hue1": 300}})
        m.handle_tool("undo", {})
        a = next(e for e in m._current["entities"] if e["id"] == "a")
        self.assertEqual(a["recipe_hue1"], 200)


class TestHandoffContract(unittest.TestCase):
    """人导出 scene.json → AI load_scene 读回，字段不丢。"""

    def test_export_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "edited_scene.json"
            p.write_text(json.dumps(SAMPLE, ensure_ascii=False, indent=2), encoding="utf-8")
            r = m.handle_tool("load_scene", {"name": str(p)})
            self.assertTrue(r.get("ok"), str(r))
            st = m.handle_tool("scene_state", {})["scene"]
            b = next(e for e in st["entities"] if e["id"] == "b")
            self.assertEqual(b["recipe"], "cells")
            self.assertEqual(b["recipe_hue2"], 280)


if __name__ == "__main__":
    unittest.main()
