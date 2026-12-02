"""v7.2 LLM 适配层：结构化输出解析 + 幻觉防护 + 降级。

不依赖真实 API 调用（那是集成测试）——测纯逻辑：
- JSON 解析（容忍 ```json 包裹）
- 工具/参数白名单校验
- 无 key 降级到规则版
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import llm  # noqa: E402


class TestParseJSON(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(llm._parse_json('{"title":"OK","plan":[]}')["title"], "OK")

    def test_markdown_wrapped(self):
        self.assertEqual(llm._parse_json('```json\n{"title":"OK"}\n```')["title"], "OK")

    def test_with_surrounding_text(self):
        self.assertEqual(llm._parse_json('好的：\n{"title":"OK"}\n就这样')["title"], "OK")

    def test_invalid(self):
        with self.assertRaises(ValueError):
            llm._parse_json("不是 JSON")


class TestPrompt(unittest.TestCase):
    def test_prompt_has_real_tools(self):
        p = llm.system_prompt()
        self.assertIn("patch_scene", p)
        self.assertIn("compile_agx", p)
        self.assertIn("JSON", p)
        self.assertIn("禁止追问用户", p)

    def test_allowed_tools_exist(self):
        import mcp_server as m
        names = {t["name"] for t in m.TOOLS}
        self.assertTrue(llm.ALLOWED <= names, f"白名单幻觉工具: {llm.ALLOWED - names}")


class TestFallback(unittest.TestCase):
    def test_no_key_falls_back(self):
        def fake(text):
            return {"title": "规则版", "tool": "render", "args": {"name": "x"}}
        with patch.object(llm, "config", return_value={}):
            r = llm.propose("随便", fallback=fake)
        self.assertEqual(r["source"], "rules")
        self.assertEqual(r["title"], "规则版")


if __name__ == "__main__":
    unittest.main()
