"""Python 版 MCP server (stdio JSON-RPC 2.0)。

与 Rust 版 src/bin/mcp_server.rs 协议一致，用于两端对比验证。
运行: python3 mcp_server.py
"""
from __future__ import annotations

import json
import sys
from typing import Any

from engine.engine import Engine
from engine.mcp_content import prompts_get, prompts_list, resources_list, resources_read
from engine.tools import TOOL_SCHEMAS, call_tool

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "ai-native-game-engine"
SERVER_VERSION = "0.1.0"


def rpc_result(id_value: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "result": result}


def rpc_error(id_value: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "error": {"code": code, "message": message}}


def mcp_tools() -> dict[str, Any]:
    return {
        "tools": [
            {
                "name": spec["name"],
                "description": spec["description"],
                "inputSchema": spec["parameters"],
            }
            for spec in TOOL_SCHEMAS
        ]
    }


def handle_request(request: dict[str, Any], engine: Engine) -> dict[str, Any] | None:
    if "id" not in request:
        return None  # 通知不响应
    id_value = request["id"]
    method = request.get("method", "")

    if method == "initialize":
        return rpc_result(
            id_value,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
    if method == "ping":
        return rpc_result(id_value, {})
    if method == "tools/list":
        return rpc_result(id_value, mcp_tools())
    if method == "tools/call":
        params = request.get("params", {})
        name = params.get("name", "")
        result = call_tool(engine, name, params.get("arguments"))
        is_ok = result.get("ok", False)
        return rpc_result(
            id_value,
            {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": not is_ok,
            },
        )
    if method == "resources/list":
        return rpc_result(id_value, resources_list())
    if method == "resources/read":
        uri = request.get("params", {}).get("uri", "")
        result = resources_read(uri, engine)
        if result is None:
            return rpc_error(id_value, -32602, f"未知资源: {uri}")
        return rpc_result(id_value, result)
    if method == "prompts/list":
        return rpc_result(id_value, prompts_list())
    if method == "prompts/get":
        params = request.get("params", {})
        name = params.get("name", "")
        result = prompts_get(name, params.get("arguments"))
        if result is None:
            return rpc_error(id_value, -32602, f"未知提示词: {name}")
        return rpc_result(id_value, result)

    return rpc_error(id_value, -32601, f"未知方法: {method}")


def main() -> None:
    engine = Engine(seed=1)
    print(f"[{SERVER_NAME}] MCP server ready (stdio)", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            response = rpc_error(None, -32700, f"JSON 解析失败: {exc}")
            print(json.dumps(response, ensure_ascii=False), flush=True)
            continue
        response = handle_request(request, engine)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
