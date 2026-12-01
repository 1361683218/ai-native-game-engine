"""AGX 代码格式测试：Rust 编译器 + Python 加载层 + MCP 工具 + 互操作。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import agx  # noqa: E402
import mcp_server  # noqa: E402

BAD_PROP = '''func _ready():
    camera.distnace = 9.0
'''
GOOD = '''scene "test-agx":
    subject eiffel-tower
    mood night
    quality draft

func _ready():
    var tower = add_model("tower", "eiffel-tower", 33)
    camera.distance = 9.0
    at 0.0:
        call "scripts/reveal.py"::on_start
'''


class TestAgxBridge(unittest.TestCase):
    def test_compile_good_source(self):
        r = agx.compile_source(GOOD)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["scene"]["name"], "test-agx")
        self.assertTrue(r["scene"]["entities"][0]["model"].endswith(".glb"))
        self.assertEqual(len(r["scripts"]), 1)

    def test_control_flow_expands_at_compile_time(self):
        src = '''scene "flow":
    mood night
func _ready():
    for i in range(4):
        camera.distance = 2 * i + 1
    if 22 >= 18:
        fog.density = 0.008
    else:
        fog.density = 0.02
'''
        r = agx.compile_source(src)
        self.assertTrue(r["ok"], r)
        # 循环展开：最后一次赋值 i=3 → 2*3+1=7
        self.assertEqual(r["scene"]["camera"]["distance"], 7.0)
        # if 成立分支
        self.assertEqual(r["scene"]["fog"]["density"], 0.008)

    def test_compile_rejects_bad_property_with_suggestion(self):
        r = agx.compile_source(BAD_PROP)
        self.assertFalse(r["ok"])
        self.assertIn("distance", r["next"])  # 拼写建议
        self.assertIn("line", r)

    def test_load_missing_file(self):
        r = agx.load("/no/such/file.agx")
        self.assertFalse(r["ok"])
        self.assertIn("next", r)

    def test_compile_cache_hit(self):
        src = GOOD
        agx.compile_source(src)  # 首次 miss
        before = agx.cache_stats()["hit"]
        r1 = agx.compile_source(src)
        r2 = agx.compile_source(src)
        self.assertTrue(r1.get("_cached") and r2.get("_cached"))
        self.assertEqual(agx.cache_stats()["hit"], before + 2)

    def test_run_scripts_reports_missing_function(self):
        r = agx.run_scripts([{"t": 0.0, "path": "no.py", "func": "f"}])
        self.assertFalse(r[0]["ok"])
        self.assertIn("error", r[0])


class TestAgxMCPTools(unittest.TestCase):
    def test_tools_registered(self):
        names = {t["name"] for t in mcp_server.TOOLS}
        for n in ("compile_agx", "load_agx", "validate_agx", "run_agx_scripts"):
            self.assertIn(n, names)

    def test_compile_agx_via_mcp(self):
        r = mcp_server.handle_tool("compile_agx", {"source": GOOD})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["scene"]["name"], "test-agx")

    def test_validate_agx_compact(self):
        r = mcp_server.handle_tool("validate_agx", {"source": GOOD})
        self.assertTrue(r["ok"])
        self.assertTrue(r["valid"])
        self.assertNotIn("scene", r, "校验工具不该回传整场景撑爆上下文")

    def test_validate_agx_error(self):
        r = mcp_server.handle_tool("validate_agx", {"source": BAD_PROP})
        self.assertFalse(r["ok"])
        self.assertIn("distance", r["next"])

    def test_run_agx_vm_tool(self):
        src = '''scene "x":
    mood day
func _ready():
    var dummy = 0
func _update(dt):
    camera.distance = time + dt
'''
        r = mcp_server.handle_tool("run_agx_vm", {"source": src, "frames": 3, "dt": 0.5})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["frames"], 3)
        self.assertEqual(r["scene"]["camera"]["distance"], 2.0, "3帧×0.5=1.5 + dt 0.5 = 2.0: {}".format(r))
        self.assertEqual(len(r["trace"]), 3)

    def test_run_agx_vm_reports_runtime_error(self):
        src = '''func _ready():
    var dummy = 0
func _update(dt):
    camera.distance = undefined_var + 1
'''
        r = mcp_server.handle_tool("run_agx_vm", {"source": src, "frames": 1})
        self.assertFalse(r["ok"])
        self.assertEqual(r["stage"], "vm")
        self.assertIn("undefined_var", r["error"])

    def test_agx_capabilities_tool(self):
        r = mcp_server.handle_tool("agx_capabilities", {})
        self.assertTrue(r["ok"], r)
        self.assertIn("add_entity", r["methods"])
        self.assertIn("sin", r["math_functions"])
        self.assertIn("camera", r["objects"])
        self.assertEqual(r["limits"]["recursion_depth"], 16)

    def test_capabilities_match_compiler(self):
        """能力清单必须来自编译器本身，不能是手写副本（否则会撒谎）"""
        import agx
        a = agx.capabilities()
        b = mcp_server.handle_tool("agx_capabilities", {})
        self.assertEqual(a["methods"], b["methods"])
        self.assertEqual(a["limits"], b["limits"])

    def test_load_agx_example(self):
        r = mcp_server.handle_tool("load_agx", {"path": "agx/examples/night-tower.agx"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["scene"]["name"], "night-tower")

    def test_compile_agx_reports_cache_hit(self):
        src = GOOD
        mcp_server.handle_tool("compile_agx", {"source": src})  # warm
        r = mcp_server.handle_tool("compile_agx", {"source": src})
        self.assertTrue(r.get("cached"), "缓存命中应该显式告诉 AI")
        self.assertNotIn("_cached", r, "内部键不该漏给 AI")


if __name__ == "__main__":
    unittest.main()
