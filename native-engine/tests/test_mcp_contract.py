"""MCP 工具 schema 契约快照。

AI 靠 list_capabilities / 工具签名自查——如果某个工具的参数名悄悄改了，
AI 会静默调错（写了 ok:false 但 AI 看不懂为什么）。本测试把 54 个工具的
名字 + 参数名 + required 钉成基线：任何 API 改动必须显式更新基线文件，
不能无意间漂移。

更新基线（确认改动是有意的之后）：
    python3 tools/snapshot_mcp_schema.py
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402

BASELINE = ROOT / "tests" / "fixtures" / "mcp_tool_schema.json"


def current_schema() -> dict:
    schema = {}
    for t in mcp_server.TOOLS:
        params = t.get("parameters", {})
        schema[t["name"]] = {
            "params": sorted(params.get("properties", {}).keys()),
            "required": sorted(params.get("required", [])),
        }
    return schema


class TestMCPSchemaContract(unittest.TestCase):
    def test_baseline_exists(self):
        self.assertTrue(BASELINE.exists(),
                        "缺 schema 基线，运行 python3 tools/snapshot_mcp_schema.py 生成")

    def test_tool_names_match_baseline(self):
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        current = current_schema()
        added = sorted(set(current) - set(baseline))
        removed = sorted(set(baseline) - set(current))
        self.assertFalse(removed, f"工具被删/改名（会破坏 AI 已学会的调用）: {removed}")
        self.assertFalse(added, f"新增工具未登记基线（确认后运行 snapshot 脚本）: {added}")

    def test_parameters_match_baseline(self):
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        current = current_schema()
        diffs = []
        for name in sorted(set(current) & set(baseline)):
            for field in ("params", "required"):
                if current[name][field] != baseline[name][field]:
                    diffs.append(f"{name}.{field}: {baseline[name][field]} → {current[name][field]}")
        self.assertFalse(diffs,
                         "工具参数漂移（AI 自查会失效，确认后更新基线）：\n" + "\n".join(diffs))

    def test_every_tool_has_description(self):
        """空描述的工具 AI 无法发现用途——契约的一部分。"""
        empty = [t["name"] for t in mcp_server.TOOLS
                 if not t.get("description", "").strip()]
        self.assertFalse(empty, f"工具缺 description: {empty}")

    def test_action_enums_are_complete(self):
        """基线只锁参数名，不锁 enum 值——但 AI 正是靠 enum 知道能调哪些动作。

        少了 enum 项 AI 根本不会尝试那个动作，等于能力没声明出去。这里把
        几个多动作工具的 enum 钉死，删动作必须显式改测试。
        """
        expected = {
            "longtask": {"start", "brief", "audit", "status", "verify", "resume", "wait"},
        }
        by_name = {t["name"]: t for t in mcp_server.TOOLS}
        for tool, actions in expected.items():
            self.assertIn(tool, by_name, f"工具 {tool} 不存在")
            props = by_name[tool].get("parameters", {}).get("properties", {})
            got = set(props.get("action", {}).get("enum", []))
            missing = actions - got
            self.assertFalse(missing, f"{tool}.action 少了 {sorted(missing)}"
                                     f"——AI 靠 enum 发现能力，少了就不会调")

    def test_dispatch_covers_every_action_enum(self):
        """声明了 enum 就必须真的有分发分支，否则 AI 调了拿到一句'不认识'。"""
        import longtask as _lt
        for action in ("start", "brief", "audit", "status", "verify", "resume", "wait"):
            self.assertTrue(hasattr(_lt, action),
                            f"longtask 模块缺 {action}()，enum 声明了却没实现")


if __name__ == "__main__":
    unittest.main()
