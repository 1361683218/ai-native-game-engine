#!/usr/bin/env python3
"""更新 MCP 工具 schema 基线（确认 API 改动是有意之后才运行）。

基线被 tests/test_mcp_contract.py 用来检测工具名/参数的意外漂移——
AI 靠这些签名自查，静默漂移会让它调错工具却看不懂原因。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402


def main() -> None:
    schema = {}
    for t in mcp_server.TOOLS:
        params = t.get("parameters", {})
        schema[t["name"]] = {
            "params": sorted(params.get("properties", {}).keys()),
            "required": sorted(params.get("required", [])),
        }
    base = ROOT / "tests" / "fixtures" / "mcp_tool_schema.json"
    base.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(base.read_text(encoding="utf-8")) if base.exists() else {}
    added = sorted(set(schema) - set(old))
    removed = sorted(set(old) - set(schema))
    changed = [n for n in set(schema) & set(old) if schema[n] != old[n]]
    base.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"基线已更新：{len(schema)} 个工具（新增 {added} / 删除 {removed} / 变更 {sorted(changed)}）")


if __name__ == "__main__":
    main()
