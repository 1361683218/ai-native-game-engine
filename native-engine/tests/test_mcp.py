"""Native Engine MCP 工具层回归测试。

验证 AI 通过结构化工具完成闭环：
  查能力 → 建场景 → 加实体 → 校验 → 渲染（像素诊断）→ 状态回溯
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "tools" / "mcp_server.py"


def run_requests(requests: list[dict]) -> list[dict]:
    """把一批 JSON-RPC 请求喂给 MCP server，返回响应。"""
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(SERVER)], input=payload,
        capture_output=True, text=True, cwd=ROOT, timeout=120,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def tool_result(resp: dict) -> dict:
    return json.loads(resp["result"]["content"][0]["text"])


def req(rid: int, name: str, args: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


class TestMCPProtocol(unittest.TestCase):
    def test_initialize_and_tools_list(self):
        responses = run_requests([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ])
        self.assertEqual(len(responses), 2)
        info = responses[0]["result"]["serverInfo"]
        self.assertEqual(info["name"], "native-game-engine")
        tools = responses[1]["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(tools), 11)
        for expected in ("new_scene", "add_entity", "add_model", "render", "validate", "package"):
            self.assertIn(expected, names)

    def test_unknown_method(self):
        responses = run_requests([{"jsonrpc": "2.0", "id": 1, "method": "no_such_method"}])
        self.assertIn("error", responses[0])


class TestTools(unittest.TestCase):
    def test_capabilities(self):
        r = tool_result(run_requests([req(1, "list_capabilities")])[0])
        self.assertTrue(r["ok"])
        self.assertEqual(r["shapes"], ["plane", "cube", "sphere"])
        self.assertIn("fog.density", r["scene_fields"])
        self.assertIn("damaged-helmet", r["models"])
        self.assertEqual(r["max_entities"], 8)

    def test_scene_build_flow(self):
        """从零建场景 → 加实体 → 校验 → 状态回溯。"""
        responses = run_requests([
            req(1, "new_scene", {"name": "flow-test", "preset": "sunset"}),
            req(2, "set_scene", {"key": "camera.distance", "value": 18.0}),
            req(3, "add_entity", {"id": "c1", "shape": "cube", "position": [-2, 1, 0]}),
            req(4, "add_entity", {"id": "orb", "shape": "sphere", "color": [0.3, 0.9, 1.0], "emissive": 5.0}),
            req(5, "validate"),
            req(6, "scene_state"),
        ])
        results = [tool_result(r) for r in responses]
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["scene"]["name"], "flow-test")
        self.assertEqual(results[1]["scene"]["camera"]["distance"], 18.0)
        self.assertEqual(results[3]["count"], 3)  # ground + c1 + orb
        self.assertTrue(results[4]["passed"], results[4].get("problems"))
        self.assertEqual(len(results[5]["scene"]["entities"]), 3)

    def test_validation_catches_bad_input(self):
        responses = run_requests([
            req(1, "new_scene", {"name": "bad"}),
            req(2, "add_entity", {"id": "x", "shape": "dragon"}),   # 未知形状
            req(3, "set_scene", {"key": "camera.nope", "value": 1}),  # 未知字段
            req(4, "add_entity", {"id": "ground"}),  # 重复 id（默认已含 ground）
        ])
        r2, r3, r4 = (tool_result(r) for r in responses[1:4])
        self.assertFalse(r2["ok"])
        self.assertFalse(r3["ok"])
        self.assertFalse(r4["ok"])

    def test_remove_entity(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "rm"}),
            req(2, "remove_entity", {"id": "ground"}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["count"], 0)
        self.assertEqual(len(results[2]["scene"]["entities"]), 0)

    def test_add_model(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "model-flow"}),
            req(2, "add_model", {"id": "helmet", "model": "damaged-helmet", "position": [0, 1, 0]}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        ent = results[1]["entity"]
        self.assertTrue(ent["model"].endswith("DamagedHelmet.gltf"))
        self.assertEqual(ent["rotation"], [90.0, 0.0, 0.0], "应自动转正坐标系")
        self.assertEqual(results[2]["scene"]["entities"][1]["id"], "helmet")

    def test_entity_cap(self):
        requests = [req(1, "new_scene", {"name": "cap"})]
        for i in range(9):  # 已有 ground，加 9 个 → 超过上限 8
            requests.append(req(2 + i, "add_entity", {"id": f"e{i}", "shape": "cube"}))
        results = [tool_result(r) for r in run_requests(requests)]
        self.assertTrue(results[-1]["ok"] is False, "第 9 个实体应被拒绝")


class TestRenderClosedLoop(unittest.TestCase):
    def test_render_returns_pixel_diagnostics(self):
        """render 工具必须返回可判定的像素统计，这是 AI 自测的关键。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "render-test", "preset": "studio"}),
            req(2, "add_entity", {"id": "orb", "shape": "sphere", "position": [0, 1.2, 0],
                                  "color": [0.9, 0.5, 0.2], "metallic": 1.0, "roughness": 0.2}),
            req(3, "render", {"name": "render-test"}),
        ])]
        r = results[2]
        self.assertTrue(r["ok"], r.get("error"))
        stats = r["stats"]
        for key in ("avg_luma", "non_dark_ratio", "color_bins", "width", "height"):
            self.assertIn(key, stats)
        self.assertGreater(stats["non_dark_ratio"], 0.5, "画面不应几乎全黑")
        self.assertGreater(stats["color_bins"], 3, "画面不应是纯色")
        self.assertTrue(Path(r["png"]).exists(), "PNG 未生成")
        self.assertTrue(r["diagnosis"], "应返回画面诊断")


if __name__ == "__main__":
    unittest.main(verbosity=2)
