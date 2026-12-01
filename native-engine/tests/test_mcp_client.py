"""用官方 MCP SDK 客户端验证协议兼容性。

这个测试存在的意义：工具层的自测都是"自己喂 JSON-RPC 给自己读"，
绕过了 MCP 规范校验。真实客户端会严格验证 tools/list 的 inputSchema、
content part 类型等——历史上就漏掉了 parameters/inputSchema 字段名错误。
需要 pip install mcp；未安装时跳过（不阻塞 CI）。
"""
import asyncio
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import ImageContent, TextContent
    HAS_MCP = True
except ImportError:  # pragma: no cover
    HAS_MCP = False


@unittest.skipUnless(HAS_MCP, "需要 pip install mcp 才能跑真实客户端验证")
class TestRealMCPClient(unittest.TestCase):
    def test_full_protocol_roundtrip(self):
        async def run():
            params = StdioServerParameters(
                command="python3",
                args=[str(ROOT / "tools" / "mcp_server.py")],
                cwd=str(ROOT),
            )
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()

                    # 1) tools/list：每个工具必须带 inputSchema（不是 parameters）
                    init = await session.initialize()
                    self.assertEqual(init.protocol_version, "2024-11-05")

                    tools = await session.list_tools()
                    self.assertGreaterEqual(len(tools.tools), 50)  # 含 6 个 AGX 代码工具
                    tool_names = {t.name for t in tools.tools}
                    self.assertIn("produce", tool_names, "任务级编排工具必须暴露给真实客户端")
                    self.assertIn("render_video", tool_names, "出片工具必须暴露给真实客户端")
                    self.assertIn("scene_doctor", tool_names, "场景体检工具必须暴露给真实客户端")
                    self.assertIn("search", tool_names, "检索工具必须暴露给真实客户端")
                    self.assertIn("compile_scene", tool_names, "编译器必须暴露给真实客户端")
                    self.assertIn("save_agix", tool_names, ".agix 落盘工具必须暴露给真实客户端")

                    # .agix 存取走真实客户端验一次
                    saved = await session.call_tool("save_agix", {
                        "name": "client-spec", "spec": {
                            "subject": "eiffel-tower",
                            "intent": {"mood": "夜景", "shot": "特写", "height": 33},
                        }})
                    sb = json.loads(saved.content[0].text)
                    self.assertTrue(sb["ok"])
                    self.assertEqual(sb["suffix"], ".agix")
                    compiled = await session.call_tool("compile_scene", {
                        "agix_file": "client-spec", "include_image": False})
                    cb = json.loads(compiled.content[0].text)
                    self.assertTrue(cb["ok"])
                    self.assertEqual(cb["resolved"]["mood"], "night")

                    # 检索走真实客户端验一次：命中带 next，空结果明确 found=false
                    found = await session.call_tool("search", {"query": "夜景 地标"})
                    fb = json.loads(found.content[0].text)
                    self.assertTrue(fb["found"])
                    self.assertTrue(all(h.get("next") for h in fb["hits"]))
                    miss = await session.call_tool("search", {"query": "量子纠缠披萨"})
                    self.assertFalse(json.loads(miss.content[0].text)["found"])
                    for t in tools.tools:
                        self.assertTrue(hasattr(t, "input_schema"),
                                        f"{t.name} 缺少 inputSchema，官方客户端会拒绝连接")

                    # prompts 路径也要验：tools/list 的字段名 bug 曾经全员中招
                    prompts = await session.list_prompts()
                    names = [p.name for p in prompts.prompts]
                    self.assertEqual(names, ["build_scene", "iterate_scene", "cinematic_video"])
                    for pname in names:
                        got = await session.get_prompt(pname)
                        self.assertTrue(got.messages[0].content.text)

                    # 2) render：图片必须是独立 ImageContent，文本不能塞 base64
                    await session.call_tool("new_scene", {"name": "client-test", "preset": "studio"})
                    await session.call_tool("add_model", {"id": "tw", "model": "eiffel-tower"})
                    await session.call_tool("frame_subject", {"entity_id": "tw", "apply": True})
                    res = await session.call_tool("render", {"name": "client-test", "time": 1.0})
                    texts = [p for p in res.content if isinstance(p, TextContent)]
                    images = [p for p in res.content if isinstance(p, ImageContent)]
                    self.assertEqual(len(texts), 1)
                    self.assertEqual(len(images), 1)
                    self.assertLess(len(texts[0].text), 5000, "base64 不应污染 text content")
                    self.assertEqual(images[0].mime_type, "image/png")
                    self.assertTrue(images[0].data.startswith("iVBOR"))

                    # 3) 任务级 produce：一次调用完成 11 步，text 保持精简
                    made = await session.call_tool("produce", {
                        "name": "client-produce", "subject": "eiffel-tower",
                        "preset": "night", "target_height": 33,
                        "camera_path": "arc_reveal", "include_image": False,
                    })
                    body = json.loads(made.content[0].text)
                    self.assertTrue(body["ok"])
                    self.assertEqual(body["steps_done"], 12)
                    self.assertLess(len(made.content[0].text), 10000,
                                    "编排结果不能把完整场景塞回 AI 上下文")
                    self.assertEqual(len([p for p in made.content if isinstance(p, ImageContent)]), 0,
                                     "include_image=false 时不应返回图片")

                    # 4) 错误工具调用：isError + next 建议
                    err = await session.call_tool("add_model", {"id": "x", "model": "no.glb"})
                    self.assertTrue(err.is_error)
                    body = json.loads(err.content[0].text)
                    self.assertIn("next", body)

        # 真实 MCP 是子进程，没法在父进程覆盖 AGIX_DIR；跑完清掉落盘产物，别污染仓库
        artefact = ROOT / "agix" / "client-spec.agix"
        try:
            asyncio.run(run())
        finally:
            artefact.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
