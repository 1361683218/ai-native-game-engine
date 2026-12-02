"""运行时反射门禁。

反射是 AI 自查的基础：AI 问"实体有什么字段/类型/值"必须拿到真答案。
本测试钉住三条：
  1. schema 从 Rust 源码抽取——Rust 加字段后自动可见，不需手抄 Python 表
  2. 反射读的是当前值，不是默认值
  3. 场景里的死元数据（引擎不认的字段）必须报出来——scene.subject 那类假功能不能再发生
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402
from reflect import reflect_entity, reflect_scene, schema  # noqa: E402


class TestRuntimeReflection(unittest.TestCase):
    def test_schema_extracted_from_rust(self):
        s = schema()
        self.assertIn("Entity", s)
        self.assertIn("ParticleEmitter", s)
        ent = s["Entity"]["fields"]
        for name in ("id", "shape", "position", "metallic", "glass"):
            self.assertIn(name, ent, f"Rust Entity 有 {name}，反射 schema 必须有")
        self.assertEqual(ent["position"]["kind"], "vec3")
        self.assertEqual(ent["metallic"]["kind"], "float")
        self.assertEqual(ent["id"]["kind"], "string")

    def test_schema_tracks_rust_changes(self):
        """往 Rust struct 加字段后，schema 必须立刻可见（防漂移）。"""
        src = (ROOT / "crates" / "engine-scene" / "src" / "lib.rs").read_text(encoding="utf-8")
        m = src.split("pub struct Decal {")[1].split("\n}")[0]
        rust_fields = {line.strip().split()[1].rstrip(":")
                       for line in m.splitlines() if line.strip().startswith("pub ")}
        reflected = set(schema()["Decal"]["fields"])
        self.assertEqual(rust_fields, reflected, "Decal 的 Rust 字段与反射 schema 不一致")

    def test_reflect_reads_current_values(self):
        e = {"id": "x", "shape": "sphere", "radius": 2.5, "metallic": 0.9}
        r = reflect_entity(e)
        self.assertEqual(r["fields"]["radius"]["value"], 2.5)
        self.assertEqual(r["fields"]["metallic"]["value"], 0.9)
        self.assertEqual(r["fields"]["radius"]["rust_type"], "f32")

    def test_dead_metadata_detected(self):
        """scene.subject 那类字段：JSON 里有但引擎不认 → 必须报出来。"""
        scene = {"entities": [{"id": "x", "shape": "cube",
                               "subject": "一朵花", "position": [0, 0, 0]}]}
        r = reflect_scene(scene)
        self.assertIsNotNone(r["dead_metadata_warning"], "死元数据必须被检出")
        self.assertEqual(r["dead_metadata_warning"][0]["fields"], ["subject"])

    def test_clean_scene_no_warning(self):
        scene = {"entities": [{"id": "x", "shape": "cube", "position": [0, 0, 0]}]}
        self.assertIsNone(reflect_scene(scene)["dead_metadata_warning"])

    def test_mcp_tool_wired(self):
        """reflect 必须作为 MCP 工具可调用，不能只是 Python 内部函数。"""
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertIn("reflect", names)
        mcp_server.handle_tool("new_scene", {"name": "reflect-probe"})
        mcp_server.handle_tool("add_entity", {"shape": "cube"})
        r = mcp_server.handle_tool("reflect", {})
        self.assertTrue(r["ok"])
        self.assertEqual(r["entity_count"], 1)
        s = mcp_server.handle_tool("reflect", {"schema_only": True})
        self.assertIn("Entity", s["schema"])


if __name__ == "__main__":
    unittest.main()
